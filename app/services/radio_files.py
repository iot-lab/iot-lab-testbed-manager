# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Files of a radio measure, as iot-lab-radio writes them, and their checks.

A measure is a directory:

- measure.json: site, radio, dates, channels, powers, counts
- nodes.csv: every node of the campaign, its position and its status
- rounds.csv: per node and configuration, the frames it sent and whether
  its counts were read
- links.csv.gz: per direction of a pair and configuration, the frames
  received and their signal strength; only the links with a frame received

A pair whose sender sent and whose receiver was read has no link when it has
no line; with a node that was not measured the link is unknown.
"""

import csv
import gzip
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from pydantic import ValidationError

from app.schemas.radio import NODE_PATTERN, MeasureDescription, NodeStatus

MEASURE_FILE = "measure.json"
NODES_FILE = "nodes.csv"
ROUNDS_FILE = "rounds.csv"
LINKS_FILE = "links.csv.gz"
MEASURE_FILES = (MEASURE_FILE, NODES_FILE, ROUNDS_FILE, LINKS_FILE)

NODES_COLUMNS = ["node", "archi", "x", "y", "z", "status"]
ROUNDS_COLUMNS = ["node", "channel", "power", "sent", "dumped", "other"]
LINKS_COLUMNS = [
    "tx",
    "rx",
    "channel",
    "power",
    "sent",
    "received",
    "rssi_mean",
    "rssi_std",
    "rssi_min",
    "rssi_max",
    "lqi_mean",
]

# The means are written with one decimal
_ROUNDING = 0.05

Config = tuple[int, int]


class RadioFormatError(ValueError):
    """A file of a measure is not what it should be."""


class NodeRow(NamedTuple):
    """A line of nodes.csv."""

    node: str
    archi: str
    x: str
    y: str
    z: str
    status: str

    @property
    def position(self) -> tuple[str, str, str]:
        return self.x, self.y, self.z


class RoundRow(NamedTuple):
    """A line of rounds.csv."""

    node: str
    channel: int
    power: int
    sent: int
    dumped: bool
    other: int


class LinkRow(NamedTuple):
    """A line of links.csv.gz."""

    tx: str
    rx: str
    channel: int
    power: int
    sent: int
    received: int
    rssi_mean: float
    rssi_std: float
    rssi_min: int
    rssi_max: int
    lqi_mean: float | None


@dataclass
class MeasureContent:
    """What the files of a measure hold, once checked.

    :param description: its measure.json
    :param nodes: its nodes, by name
    :param configurations: the configurations whose round was run
    :param links: its links per configuration
    :param heard: nodes that at least one node received
    :param hearing: nodes that received at least one node
    """

    description: MeasureDescription
    nodes: dict[str, NodeRow]
    configurations: set[Config] = field(default_factory=set)
    links: Counter[Config] = field(default_factory=Counter)
    heard: set[str] = field(default_factory=set)
    hearing: set[str] = field(default_factory=set)

    @property
    def measured(self) -> list[str]:
        """Names of the nodes that were measured."""
        return [
            name
            for name, node in self.nodes.items()
            if node.status == NodeStatus.measured
        ]


def read_description(path: Path) -> MeasureDescription:
    """The measure.json of a measure."""
    try:
        return MeasureDescription.model_validate_json(path.read_bytes())
    except (ValidationError, ValueError) as exc:
        raise RadioFormatError(f"{MEASURE_FILE}: {_first_line(exc)}") from exc


def _first_line(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        error = exc.errors()[0]
        return f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
    return str(exc)


def _rows(lines: Iterator[str], columns: list[str], name: str) -> Iterator[list[str]]:
    """Lines of a CSV file after its header, which is checked."""
    reader = csv.reader(lines)
    if next(reader, None) != columns:
        raise RadioFormatError(f"{name}: the columns must be {','.join(columns)}")
    for row in reader:
        if len(row) != len(columns):
            raise RadioFormatError(
                f"{name} line {reader.line_num}: {len(columns)} values expected"
            )
        yield row


def read_nodes(path: Path) -> dict[str, NodeRow]:
    """The nodes of a measure, by name."""
    nodes: dict[str, NodeRow] = {}
    statuses = {status.value for status in NodeStatus}
    with open(path, newline="") as lines:
        for row in _rows(lines, NODES_COLUMNS, NODES_FILE):
            node = NodeRow(*row)
            if not NODE_PATTERN.match(node.node) or node.node in nodes:
                raise RadioFormatError(f"{NODES_FILE}: invalid node {node.node}")
            if node.status not in statuses:
                raise RadioFormatError(f"{NODES_FILE}: invalid status {node.status}")
            nodes[node.node] = node
    return nodes


def read_rounds(path: Path) -> dict[tuple[str, int, int], RoundRow]:
    """What each node did in each configuration, by (node, channel, power)."""
    rounds: dict[tuple[str, int, int], RoundRow] = {}
    with open(path, newline="") as lines:
        for line, row in enumerate(_rows(lines, ROUNDS_COLUMNS, ROUNDS_FILE), 2):
            try:
                node, channel, power, sent, dumped, other = row
                round_row = RoundRow(
                    node,
                    int(channel),
                    int(power),
                    int(sent),
                    {"0": False, "1": True}[dumped],
                    int(other),
                )
            except (ValueError, KeyError) as exc:
                raise RadioFormatError(f"{ROUNDS_FILE} line {line}: {exc}") from exc
            key = (round_row.node, round_row.channel, round_row.power)
            if key in rounds or round_row.sent < 0 or round_row.other < 0:
                raise RadioFormatError(f"{ROUNDS_FILE} line {line}: invalid values")
            rounds[key] = round_row
    return rounds


def iter_links(path: Path) -> Iterator[LinkRow]:
    """The links of a measure, one direction of a pair at a time."""
    try:
        with gzip.open(path, "rt", newline="") as lines:
            for line, row in enumerate(_rows(lines, LINKS_COLUMNS, LINKS_FILE), 2):
                try:
                    yield LinkRow(
                        row[0],
                        row[1],
                        int(row[2]),
                        int(row[3]),
                        int(row[4]),
                        int(row[5]),
                        float(row[6]),
                        float(row[7]),
                        int(row[8]),
                        int(row[9]),
                        float(row[10]) if row[10] else None,
                    )
                except ValueError as exc:
                    raise RadioFormatError(f"{LINKS_FILE} line {line}: {exc}") from exc
    except (OSError, EOFError) as exc:
        raise RadioFormatError(f"{LINKS_FILE}: {exc}") from exc


def _check_link(
    link: LinkRow, rounds: dict[tuple[str, int, int], RoundRow]
) -> str | None:
    """What is wrong with a link, None when nothing is."""
    sender = rounds.get((link.tx, link.channel, link.power))
    receiver = rounds.get((link.rx, link.channel, link.power))
    if link.tx == link.rx or sender is None or receiver is None:
        return "nodes without a round in this configuration"
    if sender.sent != link.sent or link.sent <= 0:
        return "sent is not what the sender sent in the round"
    if not receiver.dumped:
        return "the counts of the receiver were not read in the round"
    if not 1 <= link.received <= link.sent:
        return "received must be between 1 and sent"
    if not (
        -128 <= link.rssi_min <= link.rssi_max <= 127
        and link.rssi_min - _ROUNDING <= link.rssi_mean <= link.rssi_max + _ROUNDING
        and link.rssi_std >= 0
    ):
        return "invalid RSSI"
    if link.lqi_mean is not None and not 0 <= link.lqi_mean <= 255:
        return "invalid LQI"
    return None


def check_measure(directory: Path, site: str, radio: str) -> MeasureContent:
    """Checks the files of a measure against each other.

    :param directory: directory of the files
    :param site: site the measure is uploaded for
    :param radio: radio the measure is uploaded for
    :raises RadioFormatError: a file is wrong, with the first problem found
    """
    description = read_description(directory / MEASURE_FILE)
    if description.site != site or description.radio != radio:
        raise RadioFormatError(
            f"{MEASURE_FILE}: measure of {description.radio} on {description.site}"
        )
    nodes = read_nodes(directory / NODES_FILE)
    content = MeasureContent(description, nodes)
    if description.candidates != len(nodes) or description.measured != len(
        content.measured
    ):
        raise RadioFormatError(
            f"{MEASURE_FILE}: candidates and measured differ from {NODES_FILE}"
        )

    rounds = read_rounds(directory / ROUNDS_FILE)
    configurations = {
        (channel, power)
        for channel in description.channels
        for power in description.powers
    }
    for node, channel, power in rounds:
        if node not in nodes or (channel, power) not in configurations:
            raise RadioFormatError(
                f"{ROUNDS_FILE}: unknown node or configuration: "
                f"{node}, channel {channel}, power {power}"
            )
        content.configurations.add((channel, power))

    for line, link in enumerate(iter_links(directory / LINKS_FILE), 2):
        problem = _check_link(link, rounds)
        if problem is not None:
            raise RadioFormatError(f"{LINKS_FILE} line {line}: {problem}")
        content.links[(link.channel, link.power)] += 1
        content.heard.add(link.tx)
        content.hearing.add(link.rx)
    return content
