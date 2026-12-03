# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Radio measures of the sites: storage, checks at upload, current view.

    <radio path>/<site>/<radio>/
        measures/<id>/      the uploaded files, never changed, and state.json
        current.sqlite      the view the API reads (radio_view.py)
        current.json        its summary

A measure that passes the checks is published: the view is built again from
the published measures. One that fails them stays a draft until an admin
publishes or rejects it. The old measures are removed after a number of
months.
"""

import json
import logging
import re
import shutil
import sqlite3
import tarfile
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from app.clients.oar_client import OarClient
from app.core.config import Settings
from app.schemas.radio import (
    MEASURE_ID_PATTERN,
    SITE_PATTERN,
    Check,
    MeasureState,
    Radio,
    measure_id,
    parse_date,
)
from app.services.radio_files import (
    MEASURE_FILE,
    MEASURE_FILES,
    NODES_FILE,
    MeasureContent,
    RadioFormatError,
    check_measure,
    read_description,
    read_nodes,
)
from app.services.radio_view import (
    PublishedMeasure,
    RadioView,
    build_view,
    read_summary,
)

logger = logging.getLogger(__name__)

STATE_FILE = "state.json"
_MEASURES = "measures"
_UPLOAD_PREFIX = "upload-"

# A configuration of the last measure with fewer links than this is not
# compared with: a few links more or less mean nothing
_LINKS_COMPARED_FROM = 10


def _check_line(check: dict[str, Any]) -> str:
    result = "ok" if check["ok"] else "FAILED"
    return f"- {check['name']}: {result}, {check['detail']}"


def _public_member(member: tarfile.TarInfo) -> tarfile.TarInfo:
    """A file of a downloaded archive, without the account of the server."""
    member.uid = member.gid = 0
    member.uname = member.gname = ""
    member.mode = 0o644
    return member


class RadioService:
    def __init__(self, oar_client: OarClient, settings: Settings) -> None:
        self._oar = oar_client
        self._settings = settings

    def _root(self) -> Path:
        if self._settings.radio_path:
            return Path(self._settings.radio_path)
        return Path(self._settings.experiments_home_path) / "radio"

    def directory(self, site: str, radio: str) -> Path:
        """Directory of a site and radio.

        :raises ValueError: a name that cannot be one of a site or a radio
        """
        if not re.match(SITE_PATTERN, site) or radio not in set(Radio):
            raise ValueError(f"Invalid site or radio: {site}, {radio}")
        return self._root() / site / radio

    def _measure_dir(self, site: str, radio: str, measure: str) -> Path:
        if not re.match(MEASURE_ID_PATTERN, measure):
            raise ValueError(f"Invalid measure: {measure}")
        directory = self.directory(site, radio) / _MEASURES / measure
        if not directory.is_dir():
            raise FileNotFoundError(f"No measure {measure}")
        return directory

    # --- view -------------------------------------------------------------

    def summaries(self, site: str | None = None) -> list[dict[str, Any]]:
        """Summary of the view of each radio, of one site or of all."""
        root = self._root()
        sites = [root / site] if site else sorted(root.glob("*"))
        summaries = []
        for site_dir in sites:
            for radio in Radio:
                summary = read_summary(site_dir / radio)
                if summary is not None:
                    summaries.append({"site": site_dir.name, "radio": radio, **summary})
        return summaries

    def _configuration(
        self, site: str, radio: str, channel: int | None, power: int | None
    ) -> tuple[int, int]:
        """Configuration asked, the default one of the view when omitted."""
        summary = read_summary(self.directory(site, radio))
        if summary is None:
            raise FileNotFoundError(f"No radio measure of {radio} on {site}")
        channel = summary["default"]["channel"] if channel is None else channel
        power = summary["default"]["power"] if power is None else power
        if channel not in summary["channels"] or power not in summary["powers"]:
            raise ValueError(
                f"Configuration not measured: channel {channel}, power {power}"
            )
        return channel, power

    def links(
        self,
        site: str,
        radio: str,
        channel: int | None = None,
        power: int | None = None,
        node: str | None = None,
        nodes: list[str] | None = None,
        min_prr: float | None = None,
        min_rssi: float | None = None,
    ) -> dict[str, Any]:
        """Links of a configuration: all, those of a node, or those inside
        a set of nodes."""
        channel, power = self._configuration(site, radio, channel, power)
        view = RadioView(self.directory(site, radio))
        try:
            rows, truncated = view.links(channel, power, node, nodes, min_prr, min_rssi)
            names = None
            if nodes is not None:
                names = set(nodes)
            elif node is not None:
                names = {node} | {row[0] for row in rows} | {row[1] for row in rows}
            view_nodes = view.nodes(channel, power, names)
        finally:
            view.close()
        return {
            "site": site,
            "radio": radio,
            "configuration": {"channel": channel, "power": power},
            "nodes": [
                {
                    "node": name,
                    "network_address": f"{name}.{site}.iot-lab.info",
                    "x": x,
                    "y": y,
                    "z": z,
                    "measured": measured,
                }
                for name, x, y, z, measured in view_nodes
            ],
            "items": [
                {
                    "tx": tx,
                    "rx": rx,
                    "sent": sent,
                    "received": received,
                    "prr": round(received / sent, 3),
                    "rssi": rssi_mean,
                    "rssi_std": rssi_std,
                    "rssi_min": rssi_min,
                    "rssi_max": rssi_max,
                    "lqi": lqi_mean,
                    "measure": measure,
                }
                for (
                    tx,
                    rx,
                    sent,
                    received,
                    rssi_mean,
                    rssi_std,
                    rssi_min,
                    rssi_max,
                    lqi_mean,
                    measure,
                ) in rows
            ],
            "truncated": truncated,
        }

    def neighbors(
        self,
        site: str,
        radio: str,
        channel: int | None = None,
        power: int | None = None,
        min_prr: float = 0.0,
    ) -> dict[str, Any]:
        """Per node of the view, the nodes it hears and is heard by."""
        channel, power = self._configuration(site, radio, channel, power)
        view = RadioView(self.directory(site, radio))
        try:
            counts = view.neighbors(channel, power, min_prr)
            view_nodes = view.nodes(channel, power)
        finally:
            view.close()
        return {
            "site": site,
            "radio": radio,
            "configuration": {"channel": channel, "power": power},
            "items": [
                {
                    "node": name,
                    "network_address": f"{name}.{site}.iot-lab.info",
                    "measured": measured,
                    "hears": counts.get(name, (0, 0))[0],
                    "heard_by": counts.get(name, (0, 0))[1],
                }
                for name, _, _, _, measured in view_nodes
            ],
        }

    # --- measures ---------------------------------------------------------

    def _state(self, directory: Path) -> dict[str, Any]:
        state: dict[str, Any] = json.loads((directory / STATE_FILE).read_text())
        return state

    def _info(self, directory: Path) -> dict[str, Any]:
        description = read_description(directory / MEASURE_FILE)
        state = self._state(directory)
        return {
            "id": directory.name,
            "state": state["state"],
            "start": description.start,
            "stop": description.stop,
            "channels": description.channels,
            "powers": description.powers,
            "candidates": description.candidates,
            "measured": description.measured,
            "complete": description.complete,
            "links": sum(state["links"].values()),
            "checks": state["checks"],
        }

    def _measure_dirs(self, site: str, radio: str) -> list[Path]:
        """Directories of the measures kept, newest first."""
        measures = self.directory(site, radio) / _MEASURES
        return sorted(
            (path for path in measures.glob("*") if (path / STATE_FILE).is_file()),
            reverse=True,
        )

    def measures(self, site: str, radio: str) -> list[dict[str, Any]]:
        """The measures kept for a site and radio, newest first."""
        return [self._info(directory) for directory in self._measure_dirs(site, radio)]

    def measure(self, site: str, radio: str, measure: str) -> dict[str, Any]:
        """A measure: its description, its state and its nodes."""
        directory = self._measure_dir(site, radio, measure)
        state = self._state(directory)
        return {
            "id": measure,
            "state": state["state"],
            "checks": state["checks"],
            "measure": json.loads((directory / MEASURE_FILE).read_text()),
            "nodes": [
                node._asdict() for node in read_nodes(directory / NODES_FILE).values()
            ],
        }

    def archive(self, site: str, radio: str, measure: str) -> tuple[Path, str]:
        """The files of a measure in one archive.

        :returns: the archive, to remove once sent, and the name to give it
        """
        directory = self._measure_dir(site, radio, measure)
        with tempfile.NamedTemporaryFile(suffix=".tar", delete=False) as archive:
            with tarfile.open(fileobj=archive, mode="w") as tar:
                for name in MEASURE_FILES:
                    tar.add(
                        directory / name,
                        arcname=f"{measure}/{name}",
                        filter=_public_member,
                    )
        return Path(archive.name), f"radio-{site}-{radio}-{measure}.tar"

    # --- upload -----------------------------------------------------------

    async def known_nodes(self, site: str) -> set[str]:
        """Names of the nodes of a site, from the inventory of the testbed."""
        suffix = f".{site}.iot-lab.info"
        properties = await self._oar.get_nodes_properties_by_na()
        return {
            address.removesuffix(suffix)
            for address in properties
            if address.endswith(suffix)
        }

    def new_upload(self, site: str, radio: str) -> Path:
        """Directory getting the files of an upload, before they are checked."""
        measures = self.directory(site, radio) / _MEASURES
        measures.mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix=_UPLOAD_PREFIX, dir=measures))

    def _published(self, site: str, radio: str) -> list[PublishedMeasure]:
        """The published measures, newest first."""
        return [
            PublishedMeasure(
                directory.name, directory, read_description(directory / MEASURE_FILE)
            )
            for directory in self._measure_dirs(site, radio)
            if self._state(directory)["state"] == MeasureState.published
        ]

    def _checks(self, site: str, radio: str, content: MeasureContent) -> list[Check]:
        """What decides whether a measure is published at once."""
        measured = len(content.measured)
        candidates = max(len(content.nodes), 1)
        checks = [
            Check(
                name="measured",
                ok=measured / candidates >= self._settings.radio_min_measured,
                detail=f"{measured} of {len(content.nodes)} nodes measured",
            )
        ]
        published = self._published(site, radio)
        if published:
            checks.append(self._links_check(content, published[0]))
        return checks

    def _links_check(self, content: MeasureContent, last: PublishedMeasure) -> Check:
        """Fails when a configuration lost more than half of the links it
        had in the last published measure: a bug of the firmware or of the
        collector must not replace a good map by an empty one."""
        previous: dict[str, int] = self._state(last.directory)["links"]
        fewer = []
        for channel, power in sorted(content.configurations):
            before = previous.get(f"{channel}/{power}", 0)
            links = content.links[(channel, power)]
            if before >= _LINKS_COMPARED_FROM and links < before / 2:
                fewer.append(
                    f"channel {channel} power {power}: {links} links, {before} before"
                )
        return Check(
            name="links",
            ok=not fewer,
            detail="; ".join(fewer[:5]) or f"compared with the measure {last.id}",
        )

    def store(
        self, site: str, radio: str, upload: Path, user: str, known: set[str]
    ) -> tuple[dict[str, Any], MeasureContent]:
        """Checks the files of an upload and keeps them as a measure.

        :param upload: directory of the files, from ``new_upload``; removed
            when the measure is refused
        :param user: who uploads
        :param known: names of the nodes of the site
        :returns: the measure (id, state, checks) and what its files hold
        :raises RadioFormatError: the files are wrong
        :raises FileExistsError: the measure was already uploaded
        """
        try:
            content = check_measure(upload, site, radio)
            unknown = sorted(set(content.nodes) - known)
            if unknown:
                raise RadioFormatError(
                    f"{NODES_FILE}: nodes unknown on {site}: {', '.join(unknown[:10])}"
                )
            measure = measure_id(content.description.start)
            directory = upload.parent / measure
            if directory.exists():
                raise FileExistsError(f"Measure {measure} already uploaded")
            checks = self._checks(site, radio, content)
            state = (
                MeasureState.published
                if all(check.ok for check in checks)
                else MeasureState.draft
            )
            self._write_state(
                upload,
                state,
                checks,
                user,
                {
                    f"{channel}/{power}": count
                    for (channel, power), count in sorted(content.links.items())
                },
            )
            upload.rename(directory)
        except Exception:
            shutil.rmtree(upload, ignore_errors=True)
            raise
        logger.info(
            "Radio measure %s of %s on %s uploaded by %s: %s",
            measure,
            radio,
            site,
            user,
            state.value,
        )
        return (
            {
                "id": measure,
                "state": state,
                "checks": [check.model_dump() for check in checks],
            },
            content,
        )

    def _write_state(
        self,
        directory: Path,
        state: MeasureState,
        checks: list[Check],
        user: str,
        links: dict[str, int],
    ) -> None:
        (directory / STATE_FILE).write_text(
            json.dumps(
                {
                    "state": state,
                    "checks": [check.model_dump() for check in checks],
                    "by": user,
                    "date": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "links": links,
                }
            )
        )

    def set_state(
        self, site: str, radio: str, measure: str, state: MeasureState, user: str
    ) -> dict[str, Any]:
        """Publishes or rejects a measure. The view must be built again."""
        directory = self._measure_dir(site, radio, measure)
        current = self._state(directory)
        self._write_state(
            directory,
            state,
            [Check.model_validate(check) for check in current["checks"]],
            user,
            current["links"],
        )
        logger.info(
            "Radio measure %s of %s on %s: %s by %s",
            measure,
            radio,
            site,
            state.value,
            user,
        )
        return self._info(directory)

    def delete(self, site: str, radio: str, measure: str) -> None:
        """Removes a measure. The view must be built again."""
        shutil.rmtree(self._measure_dir(site, radio, measure))

    # --- view build -------------------------------------------------------

    def rebuild(self, site: str, radio: str) -> None:
        """Builds the view from the published measures, then removes the
        measures that are too old.

        A measure the view cannot be built with goes back to draft, and the
        view is built without it.
        """
        directory = self.directory(site, radio)
        published = self._published(site, radio)
        try:
            build_view(directory, published, self._settings.radio_max_age_weeks)
        except (sqlite3.Error, RadioFormatError, OSError) as exc:
            if not published:
                raise
            last = published[0]
            logger.error(
                "Radio view of %s on %s not built with %s: %s",
                radio,
                site,
                last.id,
                exc,
            )
            state = self._state(last.directory)
            checks = [Check.model_validate(check) for check in state["checks"]]
            checks.append(Check(name="view", ok=False, detail=str(exc)))
            self._write_state(
                last.directory, MeasureState.draft, checks, state["by"], state["links"]
            )
            published = published[1:]
            build_view(directory, published, self._settings.radio_max_age_weeks)
        self._remove_old(site, radio, published)

    def _remove_old(
        self, site: str, radio: str, published: list[PublishedMeasure]
    ) -> None:
        """Removes the measures older than the months kept before the last
        published one."""
        if not published:
            return
        last = parse_date(published[0].description.start)
        limit = last - timedelta(days=31 * self._settings.radio_keep_months)
        for directory in self._measure_dirs(site, radio):
            start = parse_date(read_description(directory / MEASURE_FILE).start)
            if start < limit:
                logger.info(
                    "Radio measure %s of %s on %s removed", directory.name, radio, site
                )
                shutil.rmtree(directory)

    # --- report -----------------------------------------------------------

    def report(
        self, site: str, radio: str, measure: dict[str, Any], content: MeasureContent
    ) -> tuple[str, str]:
        """Mail to the admins about an uploaded measure: subject and body."""
        measured = set(content.measured)
        left_out = sorted(
            f"{node.node} ({node.status})"
            for node in content.nodes.values()
            if node.node not in measured
        )
        lines = [
            f"Radio measure {measure['id']} of {radio} on {site}: {measure['state']}",
            "",
            f"Nodes measured: {len(measured)} of {len(content.nodes)}",
            f"Links: {sum(content.links.values())}"
            f" in {len(content.links)} configurations",
            "",
            "Checks:",
            *(_check_line(check) for check in measure["checks"]),
        ]
        for title, names in (
            ("Nodes not measured", left_out),
            ("Measured nodes heard by no node", sorted(measured - content.heard)),
            ("Measured nodes hearing no node", sorted(measured - content.hearing)),
        ):
            if names:
                lines += ["", f"{title}: {', '.join(names)}"]
        subject = f"[IoT-LAB] radio measure of {radio} on {site}: {measure['state']}"
        return subject, "\n".join(lines) + "\n"
