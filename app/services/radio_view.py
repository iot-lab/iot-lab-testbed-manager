# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Current view of the radio links of a site, for one radio.

The view is one SQLite file, built from the published measures and only
read afterwards. It holds the last measure, completed for the nodes that
measure misses: for each direction of a pair and each configuration, the
most recent measure in which the sender sent and the receiver was read.
Older measures only count when they are recent enough and when both nodes
are still at the place they had.
"""

import json
import os
import sqlite3
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from app.schemas.radio import parse_date
from app.services.radio_files import (
    LINKS_FILE,
    NODES_FILE,
    ROUNDS_FILE,
    Config,
    LinkRow,
    MeasureDescription,
    NodeRow,
    iter_links,
    read_nodes,
    read_rounds,
)

VIEW_FILE = "current.sqlite"
SUMMARY_FILE = "current.json"

# Links given without a node or a set of nodes, at most
LINKS_LIMIT = 20000

_SCHEMA = """
CREATE TABLE measures (id TEXT PRIMARY KEY, start TEXT NOT NULL);
CREATE TABLE nodes (
    node TEXT PRIMARY KEY, archi TEXT NOT NULL,
    x TEXT NOT NULL, y TEXT NOT NULL, z TEXT NOT NULL
);
CREATE TABLE rounds (
    node TEXT NOT NULL, channel INTEGER NOT NULL, power INTEGER NOT NULL,
    measure TEXT NOT NULL,
    PRIMARY KEY (node, channel, power)
) WITHOUT ROWID;
CREATE TABLE links (
    channel INTEGER NOT NULL, power INTEGER NOT NULL,
    tx TEXT NOT NULL, rx TEXT NOT NULL,
    sent INTEGER NOT NULL, received INTEGER NOT NULL,
    rssi_mean REAL NOT NULL, rssi_std REAL NOT NULL,
    rssi_min INTEGER NOT NULL, rssi_max INTEGER NOT NULL,
    lqi_mean REAL, measure TEXT NOT NULL,
    PRIMARY KEY (channel, power, tx, rx)
) WITHOUT ROWID;
"""
_INDEX = "CREATE INDEX links_rx ON links (channel, power, rx)"

_LINK_COLUMNS = (
    "tx, rx, sent, received, rssi_mean, rssi_std, rssi_min, rssi_max, lqi_mean, measure"
)


@dataclass(frozen=True)
class PublishedMeasure:
    """A published measure: its id, its files and its description."""

    id: str
    directory: Path
    description: MeasureDescription


def _recent(
    measures: list[PublishedMeasure], max_age_weeks: int
) -> list[PublishedMeasure]:
    """The last measure and those not much older, newest first."""
    last = parse_date(measures[0].description.start)
    limit = last - timedelta(weeks=max_age_weeks)
    return [m for m in measures if parse_date(m.description.start) >= limit]


class _Covered:
    """Pairs already given by a newer measure, per configuration: those whose
    sender sent and whose receiver was read in it."""

    def __init__(self) -> None:
        self._measures: dict[Config, list[tuple[set[str], set[str]]]] = defaultdict(
            list
        )

    def add(
        self, senders: dict[Config, set[str]], readers: dict[Config, set[str]]
    ) -> None:
        for config in senders.keys() | readers.keys():
            self._measures[config].append((senders[config], readers[config]))

    def has(self, link: LinkRow) -> bool:
        return any(
            link.tx in senders and link.rx in readers
            for senders, readers in self._measures[(link.channel, link.power)]
        )


def _links_of(
    measure: PublishedMeasure, in_place: set[str], covered: _Covered
) -> Iterator[tuple[Any, ...]]:
    for link in iter_links(measure.directory / LINKS_FILE):
        if link.tx in in_place and link.rx in in_place and not covered.has(link):
            yield (link.channel, link.power, *link[:2], *link[4:], measure.id)


def build_view(
    directory: Path, measures: list[PublishedMeasure], max_age_weeks: int
) -> dict[str, Any] | None:
    """Builds the view of a site and radio from its published measures.

    The files of the view are replaced at once when the new ones are ready.

    :param directory: directory of the site and radio
    :param measures: published measures, newest first
    :param max_age_weeks: older measures completing the last one are at most
        this much older
    :returns: the summary of the view, None when there is no measure: the
        view is then removed
    """
    view = directory / VIEW_FILE
    summary_file = directory / SUMMARY_FILE
    if not measures:
        view.unlink(missing_ok=True)
        summary_file.unlink(missing_ok=True)
        return None

    recent = _recent(measures, max_age_weeks)
    last = recent[0]
    now: dict[str, NodeRow] = read_nodes(last.directory / NODES_FILE)
    building = directory / (VIEW_FILE + ".tmp")
    building.unlink(missing_ok=True)
    database = sqlite3.connect(building)
    try:
        database.executescript(_SCHEMA)
        database.executemany(
            "INSERT INTO nodes VALUES (?, ?, ?, ?, ?)",
            [(node.node, node.archi, *node.position) for node in now.values()],
        )
        covered = _Covered()
        for measure in recent:
            nodes = read_nodes(measure.directory / NODES_FILE)
            in_place = {
                name
                for name, node in nodes.items()
                if name in now and node.position == now[name].position
            }
            senders: dict[Config, set[str]] = defaultdict(set)
            readers: dict[Config, set[str]] = defaultdict(set)
            rounds = read_rounds(measure.directory / ROUNDS_FILE)
            for (name, channel, power), node_round in rounds.items():
                if name not in in_place:
                    continue
                if node_round.sent > 0:
                    senders[(channel, power)].add(name)
                if node_round.dumped:
                    readers[(channel, power)].add(name)
                if node_round.sent > 0 or node_round.dumped:
                    database.execute(
                        "INSERT OR IGNORE INTO rounds VALUES (?, ?, ?, ?)",
                        (name, channel, power, measure.id),
                    )
            database.executemany(
                "INSERT INTO links VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                _links_of(measure, in_place, covered),
            )
            covered.add(senders, readers)
        database.executemany(
            "INSERT INTO measures VALUES (?, ?)",
            [(measure.id, measure.description.start) for measure in recent],
        )
        database.execute(_INDEX)
        database.commit()
        used = {
            row[0]
            for row in database.execute(
                "SELECT measure FROM rounds UNION SELECT measure FROM links"
            )
        } | {last.id}
        links = database.execute("SELECT COUNT(*) FROM links").fetchone()[0]
        measured = database.execute(
            "SELECT COUNT(DISTINCT node) FROM rounds"
        ).fetchone()[0]
    finally:
        database.close()

    summary = {
        "measure": last.id,
        "date": last.description.start,
        "oldest": min(m.description.start for m in recent if m.id in used),
        "channels": sorted(
            {c for m in recent if m.id in used for c in m.description.channels}
        ),
        "powers": sorted(
            {p for m in recent if m.id in used for p in m.description.powers}
        ),
        "default": last.description.default.model_dump(),
        "candidates": len(now),
        "measured": measured,
        "links": links,
    }
    summary_building = directory / (SUMMARY_FILE + ".tmp")
    summary_building.write_text(json.dumps(summary))
    os.replace(building, view)
    os.replace(summary_building, summary_file)
    return summary


def read_summary(directory: Path) -> dict[str, Any] | None:
    """Summary of the view of a site and radio, None when it has none."""
    try:
        summary: dict[str, Any] = json.loads((directory / SUMMARY_FILE).read_text())
    except FileNotFoundError:
        return None
    return summary


class RadioView:
    """Requests on the view of a site and radio.

    :param directory: directory of the site and radio
    :raises FileNotFoundError: no view, nothing was published
    """

    def __init__(self, directory: Path) -> None:
        view = directory / VIEW_FILE
        if not view.is_file():
            raise FileNotFoundError("No radio measure")
        self._database = sqlite3.connect(f"file:{view}?mode=ro", uri=True)

    def close(self) -> None:
        self._database.close()

    def nodes(
        self, channel: int, power: int, names: set[str] | None = None
    ) -> list[tuple[str, str, str, str, str | None]]:
        """Nodes of the view: name, position, and the date of their measure
        in the configuration, None when they have none.

        :param names: only these nodes
        """
        rows = self._database.execute(
            "SELECT nodes.node, x, y, z, measures.start FROM nodes"
            " LEFT JOIN rounds ON rounds.node = nodes.node"
            " AND rounds.channel = ? AND rounds.power = ?"
            " LEFT JOIN measures ON measures.id = rounds.measure"
            " ORDER BY nodes.rowid",
            (channel, power),
        ).fetchall()
        return [row for row in rows if names is None or row[0] in names]

    def links(
        self,
        channel: int,
        power: int,
        node: str | None = None,
        nodes: list[str] | None = None,
        min_prr: float | None = None,
        min_rssi: float | None = None,
    ) -> tuple[list[tuple[Any, ...]], bool]:
        """Links of a configuration.

        :param node: only the links from and to this node
        :param nodes: only the links inside this set of nodes
        :param min_prr: only the links receiving at least this share of the
            frames sent
        :param min_rssi: only the links at least this strong, dBm
        :returns: the links (tx, rx, sent, received, RSSI mean, deviation,
            minimum and maximum, LQI mean, measure), and whether they were
            cut at ``LINKS_LIMIT``
        """
        where = ["channel = ?", "power = ?"]
        values: list[Any] = [channel, power]
        if min_prr is not None:
            where.append("received >= ? * sent")
            values.append(min_prr)
        if min_rssi is not None:
            where.append("rssi_mean >= ?")
            values.append(min_rssi)

        if node is not None:
            ends = []
            for end in ("tx", "rx"):
                ends.append(
                    f"SELECT {_LINK_COLUMNS} FROM links"
                    f" WHERE {' AND '.join(where)} AND {end} = ?"
                )
            query = " UNION ALL ".join(ends)
            values = [*values, node, *values, node]
        else:
            if nodes is not None:
                marks = ", ".join("?" * len(nodes))
                where.append(f"tx IN ({marks})")
                where.append(f"rx IN ({marks})")
                values += [*nodes, *nodes]
            query = f"SELECT {_LINK_COLUMNS} FROM links WHERE {' AND '.join(where)}"
        rows = self._database.execute(
            f"{query} LIMIT {LINKS_LIMIT + 1}", values
        ).fetchall()
        return rows[:LINKS_LIMIT], len(rows) > LINKS_LIMIT

    def neighbors(
        self, channel: int, power: int, min_prr: float
    ) -> dict[str, tuple[int, int]]:
        """Per node, how many nodes it hears and how many hear it, with at
        least a share of the frames received."""
        counts: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        for column, index in (("rx", 0), ("tx", 1)):
            rows = self._database.execute(
                f"SELECT {column}, COUNT(*) FROM links"
                " WHERE channel = ? AND power = ? AND received >= ? * sent"
                f" GROUP BY {column}",
                (channel, power, min_prr),
            )
            for name, count in rows:
                counts[name][index] = count
        return {name: (hears, heard_by) for name, (hears, heard_by) in counts.items()}
