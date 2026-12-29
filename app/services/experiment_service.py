# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Single-experiment lifecycle: submit, stop, reload, dispatch, scripts, archive."""

import asyncio
import json
import logging
import time
import uuid
from collections import defaultdict
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING

from app.clients.oar_client import OarClient
from app.clients.rest_client import SITE_MANAGER_TIMEOUT, RestClient
from app.core.config import Settings
from app.schemas.experiment import (
    AliasNodesExperiment,
    ExperimentSite,
    FirmwareAssociation,
    ImageAssociation,
    PhysicalNodesExperiment,
    ProfileAssociation,
    ScriptAssociation,
    ScriptConfigAssociation,
    SiteAssociations,
    WsToken,
)
from app.schemas.site_images import (
    DEFAULT_IMAGE,
    OCI,
    OCI_PREFIX,
    YOCTO_PREFIX,
    ArchiImages,
)
from app.services.user_jobs import delete_job
from app.utils.nodes import nodes_by_site

if TYPE_CHECKING:
    from app.services.site_images_service import SiteImagesService

logger = logging.getLogger(__name__)

# ─── filesystem helpers ──────────────────────────────────────────────────────


def _exp_dir(settings: Settings, user_login: str, exp_id: int) -> Path:
    base = Path(settings.experiments_home_path) / user_login / str(exp_id)
    base.mkdir(parents=True, exist_ok=True)
    return base


def _lock(exp_dir: Path) -> Path:
    return exp_dir / ".lock"


def _check_lock(exp_dir: Path, timeout: float = 10.0) -> None:
    lock = _lock(exp_dir)
    deadline = time.time() + timeout
    while lock.exists() and time.time() < deadline:
        time.sleep(0.5)
    if lock.exists():
        raise OSError(f"Lock file still present: {lock}")


def _create_lock(exp_dir: Path) -> None:
    _lock(exp_dir).touch()


def _delete_lock(exp_dir: Path) -> None:
    _lock(exp_dir).unlink(missing_ok=True)


def _read_experiment(exp_dir: Path, exp_id: int):
    exp_file = exp_dir / f"{exp_id}.json"
    if not exp_file.is_file():
        raise FileNotFoundError(f"{exp_file} doesn't exist")
    raw = exp_file.read_text()
    data = json.loads(raw)
    if data.get("type") == "alias":
        return AliasNodesExperiment.model_validate(data)
    return PhysicalNodesExperiment.model_validate(data)


def _write_experiment(exp_dir: Path, exp_id: int, exp) -> None:
    exp_file = exp_dir / f"{exp_id}.json"
    exp_file.write_text(exp.model_dump_json(exclude_none=True))


def _read_wstoken(exp_dir: Path) -> WsToken:
    f = exp_dir / "wstoken.json"
    if not f.is_file():
        raise FileNotFoundError(f"{f} doesn't exist")
    return WsToken.model_validate_json(f.read_text())


def _write_wstoken(exp_dir: Path) -> str:
    token = str(uuid.uuid4())
    (exp_dir / "wstoken.json").write_text(json.dumps({"token": token}))
    return token


def _delete_wstoken(exp_dir: Path) -> None:
    (exp_dir / "wstoken.json").unlink(missing_ok=True)


# Written by the prologue that did not start the experiment (owner
# inactive): its epilogue has nothing to stop on the sites
_START_REFUSED = "start_refused"


def _read_deployment(exp_dir: Path, exp_id: int) -> dict[str, list[str]]:
    f = exp_dir / f"{exp_id}.log"
    if not f.is_file():
        raise FileNotFoundError(f"{f} doesn't exist")
    return json.loads(f.read_text())


def _write_deployment(
    exp_dir: Path, exp_id: int, deployment: dict[str, dict[str, str]]
) -> None:
    simplified = {k: list(v.keys()) for k, v in deployment.items()}
    (exp_dir / f"{exp_id}.log").write_text(json.dumps(simplified))


def _get_exp_archive(exp_dir: Path, exp_id: int) -> Path:
    """Return existing or create a new .tar.gz archive of the experiment directory."""
    import tarfile

    for f in exp_dir.iterdir():
        if f.suffix == ".gz":
            return f

    archive_path = exp_dir / f"{exp_id}.tar.gz"
    with tarfile.open(archive_path, "w:gz") as tar:
        for f in exp_dir.iterdir():
            if f.name == "wstoken.json":
                continue
            tar.add(f, arcname=f"{exp_id}/{f.name}")
    return archive_path


def _mime_type(name: str) -> str:
    return "application/json" if name.endswith(".json") else "application/octet-stream"


# ─── site-dispatch helpers ───────────────────────────────────────────────────


def _site_image_name(imagename: str | None) -> str | None:
    """Image sent to a site manager: an image of the user as its bare
    reference, read by the site managers before and after the image choice;
    oci:<reference> kept when the bare form would read as another choice
    (oci, default, yocto:..., oci:...).

    >>> _site_image_name("oci:docker.io/a/b:1")
    'docker.io/a/b:1'
    >>> _site_image_name("oci:oci")
    'oci:oci'
    """
    if imagename is None or not imagename.startswith(OCI_PREFIX):
        return imagename
    reference = imagename.removeprefix(OCI_PREFIX)
    if reference in (OCI, DEFAULT_IMAGE) or reference.startswith(
        (YOCTO_PREFIX, OCI_PREFIX)
    ):
        return imagename
    return reference


def _create_experiment_sites(
    exp: PhysicalNodesExperiment,
    owner: str,
    nodes_by_na: dict[str, dict[str, str]],
) -> dict[str, ExperimentSite]:
    site_nodes: dict[str, set[str]] = defaultdict(set)
    for node in exp.nodes or []:
        site = (nodes_by_na.get(node) or {}).get("site", "")
        if site:
            site_nodes[site].add(node)

    result: dict[str, ExperimentSite] = {}
    for site, nodes_set in site_nodes.items():
        exp_site = ExperimentSite(owner=owner, nodes=nodes_set, duration=exp.duration)

        if exp.firmwareassociations:
            for fa in exp.firmwareassociations:
                intersect = {n for n in (fa.nodes or []) if n in nodes_set}
                if intersect:
                    exp_site.firmwareassociations.append(
                        FirmwareAssociation(
                            firmwarename=fa.firmwarename, nodes=sorted(intersect)
                        )
                    )

        if exp.profileassociations:
            for pa in exp.profileassociations:
                intersect = {n for n in (pa.nodes or []) if n in nodes_set}
                if intersect:
                    pname = pa.profilename or ""
                    exp_site.profileassociations.append(
                        ProfileAssociation(profilename=pname, nodes=sorted(intersect))
                    )
                    if exp.profiles and pname in exp.profiles:
                        exp_site.profiles[pname] = exp.profiles[pname]

        for ia in exp.get_image_associations():
            intersect = {n for n in (ia.nodes or []) if n in nodes_set}
            if intersect:
                # model_construct: the validation would add oci: again
                exp_site.imageassociations.append(
                    ImageAssociation.model_construct(
                        imagename=_site_image_name(ia.imagename),
                        nodes=sorted(intersect),
                    )
                )

        if exp.siteassociations and exp.siteassociations.script:
            script_assocs = []
            for sa in exp.siteassociations.script:
                script_sites = sa.get_script_sites()
                if not script_sites or site in script_sites:
                    script_assocs.append(
                        ScriptAssociation(scriptname=sa.scriptname, sites=sa.sites)
                    )
            if script_assocs:
                exp_site.siteassociations = (
                    exp_site.siteassociations or SiteAssociations()
                )
                exp_site.siteassociations.script = script_assocs

        if exp.siteassociations and exp.siteassociations.scriptconfig:
            config_assocs = []
            for sca in exp.siteassociations.scriptconfig:
                sca_sites = sca.get_script_sites()
                if not sca_sites or site in sca_sites:
                    config_assocs.append(
                        ScriptConfigAssociation(
                            scriptconfigname=sca.scriptconfigname, sites=sca.sites
                        )
                    )
            if config_assocs:
                exp_site.siteassociations = (
                    exp_site.siteassociations or SiteAssociations()
                )
                exp_site.siteassociations.scriptconfig = config_assocs

        result[site] = exp_site
    return result


def _site_client(url: str) -> RestClient:
    return RestClient(url, timeout=SITE_MANAGER_TIMEOUT)


class SiteManagerError(Exception):
    """A site manager call failed; names the site and the cause.

    httpx timeouts carry no message, so the exception type is used when the
    cause has none: without it the API answers 500 with an empty detail.
    """

    def __init__(self, site: str, url: str, exc: Exception) -> None:
        cause = str(exc) or type(exc).__name__
        super().__init__(f"site manager {site} ({url}): {cause}")


def _site_url(site_manager_map: dict[str, str], site: str, path: str) -> str:
    """URL of the site manager of `site`, empty (and logged) when unknown.

    The call is skipped for such a site, so its nodes are left out of the
    result: without this warning nothing would tell why.
    """
    url = site_manager_map.get(site, "")
    if not url:
        logger.warning("No site manager configured for %s: skipping %s", site, path)
    return url


def _log_nodes_result(what: str, ret: dict[str, dict[str, str]]) -> None:
    """Log a site managers result, failed nodes at WARNING.

    Results are {ret code: {node: output}}; any code but 0 is a failure.
    """
    ok: set[str] = set()
    failed: set[str] = set()
    for code, nodes in ret.items():
        if isinstance(nodes, dict):
            (ok if str(code) == "0" else failed).update(nodes)
    logger.info("%s: %d node(s) ok, %d failed", what, len(ok), len(failed))
    if failed:
        logger.warning("%s: failed nodes %s", what, sorted(failed))


async def _site_call(site: str, url: str, call) -> dict[str, dict[str, str]]:
    """Run one site manager call and parse its result."""
    try:
        raw = await call(_site_client(url))
    except Exception as exc:
        raise SiteManagerError(site, url, exc) from exc
    try:
        return json.loads(raw)
    except (ValueError, TypeError) as exc:
        raise SiteManagerError(site, url, exc) from exc


async def _dispatch(
    site_manager_map: dict[str, str],
    path: str,
    site_calls: dict[str, Callable[[RestClient], Awaitable[str]]],
) -> dict[str, dict[str, str]]:
    """Run the call of each site on its site manager, all the sites at once,
    and merge their results.

    The sites are independent: an experiment on three sites takes the time
    of its slowest site, not the sum (the Java service called them one
    after the other). Every site is called even when another fails, then
    the first failure is raised, as the sequential calls raised it.
    """
    calls = []
    for site, call in site_calls.items():
        url = _site_url(site_manager_map, site, path)
        if url:
            calls.append(_site_call(site, url, call))
    merged: dict[str, dict[str, str]] = {}
    results = await asyncio.gather(*calls, return_exceptions=True)
    for result in results:
        if isinstance(result, BaseException):
            raise result
        for k, v in result.items():
            merged.setdefault(k, {}).update(v)
    return merged


async def _dispatch_multipart(
    site_manager_map: dict[str, str],
    path: str,
    site_files: dict[str, list[tuple[str, bytes, str]]],
    params: dict | None = None,
) -> dict[str, dict[str, str]]:
    return await _dispatch(
        site_manager_map,
        path,
        {
            # files bound per site: the lambdas run after the loop
            site: lambda c, files=files: c.post_multipart(path, files, params=params)
            for site, files in site_files.items()
        },
    )


async def _dispatch_post(
    site_manager_map: dict[str, str],
    path: str,
    site_bodies: dict[str, str],
) -> dict[str, dict[str, str]]:
    return await _dispatch(
        site_manager_map,
        path,
        {
            site: lambda c, body=body: c.post(path, body)
            for site, body in site_bodies.items()
        },
    )


async def _dispatch_put(
    site_manager_map: dict[str, str],
    path: str,
    sites: set[str],
) -> dict[str, dict[str, str]]:
    return await _dispatch(
        site_manager_map, path, {site: lambda c: c.put(path) for site in sites}
    )


async def _dispatch_delete(
    site_manager_map: dict[str, str],
    path: str,
    sites: set[str],
) -> dict[str, dict[str, str]]:
    return await _dispatch(
        site_manager_map, path, {site: lambda c: c.delete(path) for site in sites}
    )


async def _dispatch_get(
    site_manager_map: dict[str, str],
    path: str,
    sites: set[str],
) -> dict[str, dict[str, str]]:
    return await _dispatch(
        site_manager_map, path, {site: lambda c: c.get(path) for site in sites}
    )


def _nodes_summary(exp) -> str:
    """Nodes of an experiment in a few words (the list may be thousands long)."""
    if isinstance(exp, AliasNodesExperiment):
        return f"{sum(a.nbnodes or 0 for a in exp.nodes or [])} node(s) by alias"
    return f"{len(exp.nodes or [])} node(s)"


def _script_sites(sites: list[str], exp_nodes: set[str]) -> set[str]:
    """Sites targeted by a script kill/status request.

    An empty list means every site of the experiment; a site may be given as
    "grenoble" or "grenoble.iot-lab.info" and must belong to the experiment
    (Java SiteAssociations.checkSiteAssociations).
    """
    exp_sites = set(nodes_by_site(list(exp_nodes)).keys())
    if not sites:
        return exp_sites
    wanted = {s.split(".")[0] for s in sites}
    unknown = wanted - exp_sites
    if unknown:
        raise ValueError(f"Invalid sites {sorted(unknown)} for the experiment")
    return wanted


# ─── service class ───────────────────────────────────────────────────────────


class ExperimentService:
    def __init__(
        self,
        oar_client: OarClient,
        settings: Settings,
        site_images: "SiteImagesService | None" = None,
    ):
        """site_images: the offers of the sites, shared by the requests to
        keep its cache (one of its own without)"""
        self._oar = oar_client
        self._settings = settings
        from app.services.firmware_service import FirmwareService
        from app.services.profiles_service import ProfilesService
        from app.services.site_images_service import SiteImagesService

        self._firmwares = FirmwareService(settings)
        self._profiles = ProfilesService(settings)
        self._site_images = site_images or SiteImagesService(settings)

    async def _check_image_offers(
        self,
        exp: PhysicalNodesExperiment | AliasNodesExperiment,
        nodes_properties: dict[str, dict[str, str]],
    ) -> None:
        """At most max_images_per_site images per site, offered by the
        site: the offers
        of the sites of the choices only are read, none without choice. A site whose
        offers are unknown (site manager unreadable, none read before) is
        left out of the offers: check_image_offers accepts there the images
        of the users only."""
        from app.services.site_images_service import (
            SiteImagesUnavailable,
            UnknownSiteError,
        )

        exp.check_images_per_site(nodes_properties, self._settings.max_images_per_site)
        sites = sorted(exp.get_image_sites(nodes_properties))
        if not sites:
            return
        results = await asyncio.gather(
            *(self._site_images.get(site) for site in sites), return_exceptions=True
        )
        offers: dict[str, dict[str, ArchiImages]] = {}
        for site, result in zip(sites, results, strict=True):
            if isinstance(result, UnknownSiteError):
                logger.error("Images of %s: no site manager configured", site)
                continue
            if isinstance(result, SiteImagesUnavailable):
                continue
            if isinstance(result, BaseException):
                raise result
            offers[site] = result
        exp.check_image_offers(nodes_properties, offers)

    def _site_map(self) -> dict[str, str]:
        return self._settings.site_manager_map

    def _resolve_exp_profiles(self, exp, user_login: str) -> dict:
        """Load the profiles referenced by the experiment from the user's store."""
        from app.services.profiles_service import _read_profile

        resolved = {}
        for name in exp.get_profile_names():
            if exp.profiles and name in exp.profiles:
                continue
            try:
                resolved[name] = _read_profile(
                    self._profiles._profile_dir(user_login), name
                )
            except FileNotFoundError:
                continue
        return resolved

    def _exp_dir(self, user_login: str, exp_id: int) -> Path:
        return _exp_dir(self._settings, user_login, exp_id)

    async def get_experiment(self, exp_id: int, user_login: str, admin: bool) -> dict:
        # the route the clients poll: the shared details of the active jobs
        job = await self._oar.get_job_details(exp_id, user_login, recent=True)
        owner = job.user if admin else user_login
        if not admin and owner != job.user:
            raise PermissionError(f"User `{user_login}` is not authorized.")
        exp_dir = self._exp_dir(owner, exp_id)
        exp = _read_experiment(exp_dir, exp_id)
        data = json.loads(job.model_dump_json(exclude_none=True))
        exp_data = json.loads(exp.model_dump_json(exclude_none=True))
        for k, v in data.items():
            if k != "nodes":
                exp_data[k] = v
        exp_data.pop("duration", None)
        exp_data.pop("reservation", None)
        return exp_data

    async def get_experiment_wstoken(
        self, exp_id: int, user_login: str, admin: bool
    ) -> WsToken:
        job = await self._oar.get_job_details(exp_id, user_login)
        owner = job.user if admin else user_login
        if not admin and owner != job.user:
            raise PermissionError(f"User `{user_login}` is not authorized.")
        if job.state != "Running":
            raise ValueError(f"Experiment state is not allowed: {job.state}")
        return _read_wstoken(self._exp_dir(owner, exp_id))

    async def get_experiment_streaming_token(self, exp_id: int) -> tuple[str, str]:
        """Experiment token and owner, for the streaming proxy (admin)

        Valid from the experiment start until its gateways are stopped: the
        token file exists, whatever the OAR job state (the gateways stream
        their last measures while the job is finishing).
        """
        job = await self._oar.get_job_details(exp_id)
        owner = job.user or ""
        return _read_wstoken(self._exp_dir(owner, exp_id)).token, owner

    async def stop_experiment(self, exp_id: int, user_login: str, admin: bool) -> dict:
        # owner and state from the details of the active jobs: a burst of
        # deletions makes one OAR API call each, the DELETE, instead of two
        job = await self._oar.get_job_details(exp_id, user_login, recent=True)
        if not admin and user_login != job.user:
            raise PermissionError(f"User `{user_login}` is not authorized.")
        if job.state not in ("Running", "Waiting", "Launching"):
            raise ValueError(f"Experiment state is not allowed: {job.state}")
        ret = await self._oar.stop_job(exp_id, user_login)
        logger.info(
            "Stop requested for experiment %d of %s by %s (state %s)",
            exp_id,
            job.user,
            user_login,
            job.state,
        )
        return ret

    async def get_experiment_deployment(
        self, exp_id: int, user_login: str, admin: bool
    ) -> dict[str, list[str]]:
        job = await self._oar.get_job_details(exp_id, user_login)
        owner = job.user if admin else user_login
        if not admin and owner != job.user:
            raise PermissionError(f"User `{user_login}` is not authorized.")
        if job.state not in ("Running", "Finishing", "Stopped", "Terminated"):
            raise ValueError(f"Experiment state is not allowed: {job.state}")
        exp_dir = self._exp_dir(owner, exp_id)
        try:
            return _read_deployment(exp_dir, exp_id)
        except FileNotFoundError:
            return {"1": list(job.nodes or [])}

    async def get_owner(self, exp_id: int) -> str:
        """Login of the owner of a job (prologue check)"""
        job = await self._oar.get_job_details(exp_id)
        return job.user or ""

    def refuse_start(self, exp_id: int, owner: str, reason: str) -> None:
        """Record that the prologue did not start the experiment, for its
        epilogue. Not recorded (error logged): the epilogue asks the sites
        to stop it, as before."""
        try:
            exp_dir = self._exp_dir(owner, exp_id)
            (exp_dir / _START_REFUSED).write_text(reason + "\n")
        except OSError as exc:
            logger.error("Start refusal of experiment %d not recorded: %s", exp_id, exc)

    async def delete_job(self, exp_id: int, owner: str, reason: str) -> bool:
        """Delete a job as its owner (best effort, errors logged)"""
        return await delete_job(self._oar, exp_id, owner, reason)

    async def start_experiment(self, exp_id: int) -> None:
        """Called by OAR prologue — dispatches experiment to site managers."""
        job = await self._oar.get_job_details(exp_id)
        exp_dir = self._exp_dir(job.user, exp_id)
        _check_lock(exp_dir)
        exp = _read_experiment(exp_dir, exp_id)

        if isinstance(exp, AliasNodesExperiment):
            nodes_by_na = await self._oar.get_nodes_properties_by_na()
            exp_nodes_props = [
                nodes_by_na[na] for na in (job.nodes or []) if na in nodes_by_na
            ]
            exp = exp.get_physical_experiment(exp_nodes_props)
            _write_experiment(exp_dir, exp_id, exp)

        nodes_by_na = await self._oar.get_nodes_properties_by_na()
        exp_sites = _create_experiment_sites(exp, job.user, nodes_by_na)  # type: ignore[arg-type]
        token = _write_wstoken(exp_dir)
        # the gateways streaming the measures authenticate with it
        for exp_site in exp_sites.values():
            exp_site.token = token

        site_files: dict[str, list[tuple[str, bytes, str]]] = {}
        for site, exp_site in exp_sites.items():
            files: list[tuple[str, bytes, str]] = []
            site_json_name = f"{exp_id}{site}.json"
            files.append(
                (
                    site_json_name,
                    exp_site.model_dump_json().encode(),
                    "application/json",
                )
            )
            for fw_name in exp_site.get_firmware_names():
                fw_path = exp_dir / fw_name
                if fw_path.is_file():
                    files.append(
                        (fw_name, fw_path.read_bytes(), "application/octet-stream")
                    )
            for script_name in exp_site.get_script_names():
                s_path = exp_dir / script_name
                if s_path.is_file():
                    files.append(
                        (script_name, s_path.read_bytes(), "application/octet-stream")
                    )
            for cfg_name in exp_site.get_script_config_names():
                c_path = exp_dir / cfg_name
                if c_path.is_file():
                    files.append(
                        (cfg_name, c_path.read_bytes(), "application/octet-stream")
                    )
            site_files[site] = files

        logger.info(
            "Start experiment %d (%s): %d node(s) on %s",
            exp_id,
            job.user,
            sum(len(es.nodes) for es in exp_sites.values()),
            sorted(exp_sites),
        )
        ret = await _dispatch_multipart(
            self._site_map(), f"experiments/{exp_id}", site_files
        )
        _write_deployment(exp_dir, exp_id, ret)
        _log_nodes_result(f"Start experiment {exp_id} ({job.user})", ret)

    async def stop_experiment_sites(self, exp_id: int) -> None:
        """Called by OAR epilogue — notifies site managers to clean up."""
        job = await self._oar.get_job_details(exp_id)
        exp_dir = self._exp_dir(job.user, exp_id)
        if (exp_dir / _START_REFUSED).is_file():
            logger.info(
                "Stop experiment %d (%s): never started on the sites (%s)",
                exp_id,
                job.user,
                (exp_dir / _START_REFUSED).read_text().strip(),
            )
            return
        sites = set(nodes_by_site(list(job.nodes or [])).keys())
        logger.info("Stop experiment %d (%s) on %s", exp_id, job.user, sorted(sites))
        try:
            ret = await _dispatch_delete(
                self._site_map(), f"experiments/{exp_id}", sites
            )
            _log_nodes_result(f"Stop experiment {exp_id} ({job.user})", ret)
        finally:
            # after the stop of the gateways: their last streamed measures
            # are sent with a valid token
            _delete_wstoken(exp_dir)

    async def get_experiment_nodes(
        self, exp_id: int, user_login: str, admin: bool
    ) -> list[dict]:
        job = await self._oar.get_job_details(exp_id, user_login)
        if not admin and user_login != job.user:
            raise PermissionError(f"User `{user_login}` is not authorized.")
        by_na = await self._oar.get_nodes_properties_by_na()
        return [by_na[na] for na in (job.nodes or []) if na in by_na]

    async def get_experiment_archive(self, exp_id: int, user_login: str) -> Path:
        job = await self._oar.get_job_details(exp_id, user_login)
        if user_login != job.user:
            raise PermissionError(f"User `{user_login}` is not authorized.")
        exp_dir = self._exp_dir(user_login, exp_id)
        return _get_exp_archive(exp_dir, exp_id)

    async def submit_experiment(
        self,
        exp_json: bytes,
        firmware_files: dict[str, bytes],
        script_files: dict[str, bytes],
        user_login: str,
    ) -> dict:
        """Submit a new experiment: validate, save files, call OAR."""
        from app.utils.firmware import (
            check_firmware_size,
            decode_base64_bytes,
            detect_format_bytes,
            firmware_md5_name,
        )

        data = json.loads(exp_json)
        if data.get("type") == "alias":
            exp: PhysicalNodesExperiment | AliasNodesExperiment = (
                AliasNodesExperiment.model_validate(data)
            )
        else:
            exp = PhysicalNodesExperiment.model_validate(data)

        # Decode firmware in memory and rename each upload to "<md5>_<name>"
        # (unless already prefixed), mirroring the Java firmware naming. The
        # firmware associations are rewritten to reference the prefixed names.
        decoded_firmware: dict[str, bytes] = {}
        exp_firmwares: dict[str, str] = {}
        upload_md5_names: dict[str, str] = {}
        for name, content in firmware_files.items():
            decoded = decode_base64_bytes(content)
            check_firmware_size(decoded, self._settings.firmware_max_size_mb)
            md5_name = firmware_md5_name(name, decoded)
            upload_md5_names[name] = md5_name
            decoded_firmware[md5_name] = decoded
            exp_firmwares[md5_name] = detect_format_bytes(decoded).value

        # Associations may reference an uploaded file, or a firmware of the
        # user's library (own firmwares, then presets). Library firmwares are
        # renamed to "<md5>_<stored filename>" and saved with the experiment
        # like uploads, so that the start request can ship them to the site
        # managers (Java checkFirmwareFileItems did the same).
        library_md5_names: dict[str, str] = {}
        for fa in exp.firmwareassociations or []:
            name = fa.firmwarename or ""
            if name in upload_md5_names:
                fa.firmwarename = upload_md5_names[name]
                continue
            if name in exp_firmwares or name in library_md5_names:
                fa.firmwarename = library_md5_names.get(name, name)
                continue
            try:
                stored = self._firmwares.get_firmware_file(user_login, name)
            except FileNotFoundError:
                continue  # reported by check_experiment
            content = stored.read_bytes()
            check_firmware_size(content, self._settings.firmware_max_size_mb)
            md5_name = firmware_md5_name(stored.name, content)
            library_md5_names[name] = md5_name
            decoded_firmware[md5_name] = content
            exp_firmwares[md5_name] = detect_format_bytes(content).value
            fa.firmwarename = md5_name

        # Coherence checks: duration/name, nodes against the testbed inventory,
        # firmware associations against attached files, and profile
        # associations against the user's profile store.
        nodes_properties = await self._oar.get_nodes_properties_by_na()
        exp_profiles = self._resolve_exp_profiles(exp, user_login)
        exp.check_experiment(nodes_properties, exp_firmwares, exp_profiles)
        await self._check_image_offers(exp, nodes_properties)
        for profile in (exp.profiles or {}).values():
            self._profiles.check_destinations(profile, user_login)
        streaming_nodes = exp.get_streaming_nodes_count()
        if streaming_nodes > self._settings.streaming_max_nodes:
            raise ValueError(
                f"{streaming_nodes} nodes stream their measures, at most "
                f"{self._settings.streaming_max_nodes} per experiment"
            )

        if isinstance(exp, PhysicalNodesExperiment):
            await self._oar.check_job_resources_state(user_login, set(exp.nodes or []))
        elif isinstance(exp, AliasNodesExperiment):
            pass  # cluster size handled inside submit_job

        ret = await self._oar.submit_job(exp, user_login)
        exp_id = ret.get("id")
        if exp_id:
            exp_dir = self._exp_dir(user_login, int(exp_id))
            _create_lock(exp_dir)
            try:
                _write_experiment(exp_dir, int(exp_id), exp)
                for name, content in decoded_firmware.items():
                    (exp_dir / name).write_bytes(content)
                for name, content in script_files.items():
                    (exp_dir / name).write_bytes(content)
            finally:
                _delete_lock(exp_dir)
            logger.info(
                "Experiment %s submitted by %s: %s, %s min, %d firmware(s)",
                exp_id,
                user_login,
                _nodes_summary(exp),
                exp.duration,
                len(decoded_firmware),
            )

        return ret

    async def reload_experiment(
        self, exp_id: int, user_login: str, scheduled: dict
    ) -> dict:
        job = await self._oar.get_job_details(exp_id, user_login)
        if user_login != job.user:
            raise PermissionError(f"User `{user_login}` is not authorized.")
        if job.state not in ("Stopped", "Terminated"):
            raise ValueError(f"Experiment state is not allowed: {job.state}")

        exp_dir = self._exp_dir(user_login, exp_id)
        exp = _read_experiment(exp_dir, exp_id)
        if exp.get_image_associations():
            # the offers of the sites may have changed since the submission
            await self._check_image_offers(
                exp, await self._oar.get_nodes_properties_by_na()
            )
        # As soon as possible without a new date: the one of the first
        # submission is over, OAR cancels a job that is too old
        exp = exp.model_copy(update={"reservation": scheduled.get("reservation")})
        if "duration" in scheduled:
            exp = exp.model_copy(update={"duration": int(scheduled["duration"])})

        ret = await self._oar.submit_job(exp, user_login)
        new_id = ret.get("id")
        if new_id:
            new_dir = self._exp_dir(user_login, int(new_id))
            _create_lock(new_dir)
            try:
                _write_experiment(new_dir, int(new_id), exp)
                for fw_name in exp.get_firmware_names():
                    src = exp_dir / fw_name
                    if src.is_file():
                        (new_dir / fw_name).write_bytes(src.read_bytes())
                for sc_name in exp.get_script_names():
                    src = exp_dir / sc_name
                    if src.is_file():
                        (new_dir / sc_name).write_bytes(src.read_bytes())
                for sc_cfg in exp.get_script_config_names():
                    src = exp_dir / sc_cfg
                    if src.is_file():
                        (new_dir / sc_cfg).write_bytes(src.read_bytes())
            finally:
                _delete_lock(new_dir)
            logger.info(
                "Experiment %d reloaded by %s as %s", exp_id, user_login, new_id
            )
        return ret

    async def run_experiment_scripts(
        self,
        exp_id: int,
        site_assoc_json: bytes,
        script_files: dict[str, bytes],
        user_login: str,
    ) -> dict[str, dict[str, str]]:
        job = await self._oar.get_job_details(exp_id, user_login)
        if user_login != job.user:
            raise PermissionError(f"User `{user_login}` is not authorized.")
        if job.state != "Running":
            raise ValueError(f"Experiment state is not allowed: {job.state}")

        from app.schemas.experiment import SiteAssociations

        sa = SiteAssociations.model_validate_json(site_assoc_json)
        exp_sites = set(nodes_by_site(list(job.nodes or [])).keys())
        sa.check_site_associations(exp_sites)

        site_files: dict[str, list[tuple[str, bytes, str]]] = {}
        for script_assoc in sa.script or []:
            sites_for = script_assoc.get_script_sites() or exp_sites
            for site in sites_for:
                files: list[tuple[str, bytes, str]] = []
                if sa.scriptconfig:
                    for sca in sa.scriptconfig:
                        cfg_sites = sca.get_script_sites() or exp_sites
                        if site in cfg_sites and sca.scriptconfigname in script_files:
                            cfg_name = sca.scriptconfigname or ""
                            files.append(
                                (
                                    cfg_name,
                                    script_files[cfg_name],
                                    "application/octet-stream",
                                )
                            )
                script_name = script_assoc.scriptname or ""
                if script_name in script_files:
                    files.append(
                        (
                            script_name,
                            script_files[script_name],
                            "application/octet-stream",
                        )
                    )
                sa_json = sa.model_dump_json()
                files.append(("siteassoc.json", sa_json.encode(), "application/json"))
                site_files[site] = files

        uri = f"experiments/{exp_id}/script/{user_login}?run"
        ret = await _dispatch_multipart(self._site_map(), uri, site_files)
        _log_nodes_result(
            f"Experiment {exp_id} ({user_login}) script run on {sorted(site_files)}",
            ret,
        )
        return ret

    async def kill_experiment_scripts(
        self, exp_id: int, sites: list[str], user_login: str
    ) -> dict[str, dict[str, str]]:
        job = await self._oar.get_job_details(exp_id, user_login)
        if user_login != job.user:
            raise PermissionError(f"User `{user_login}` is not authorized.")
        if job.state != "Running":
            raise ValueError(f"Experiment state is not allowed: {job.state}")
        targets = _script_sites(sites, job.nodes or set())
        ret = await _dispatch_put(
            self._site_map(), f"experiments/{exp_id}/script?kill", targets
        )
        _log_nodes_result(
            f"Experiment {exp_id} ({user_login}) script kill on {sorted(targets)}",
            ret,
        )
        return ret

    async def get_experiment_scripts_status(
        self, exp_id: int, sites: list[str], user_login: str
    ) -> dict[str, dict[str, str]]:
        job = await self._oar.get_job_details(exp_id, user_login)
        if user_login != job.user:
            raise PermissionError(f"User `{user_login}` is not authorized.")
        if job.state != "Running":
            raise ValueError(f"Experiment state is not allowed: {job.state}")
        return await _dispatch_get(
            self._site_map(),
            f"experiments/{exp_id}/script?status",
            _script_sites(sites, job.nodes or set()),
        )
