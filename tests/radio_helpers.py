# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Radio measures written as iot-lab-radio writes them, for the tests."""

import csv
import gzip
import json
from pathlib import Path
from typing import Any

from app.services.radio_files import (
    LINKS_COLUMNS,
    LINKS_FILE,
    MEASURE_FILE,
    NODES_COLUMNS,
    NODES_FILE,
    ROUNDS_COLUMNS,
    ROUNDS_FILE,
)

SENT = 50
POSITION = ("1.0", "2.0", "0.5")

# A link of a test measure: sender, receiver, channel, power
LinkKey = tuple[str, str, int, int]


def write_measure(
    directory: Path,
    nodes: dict[str, str],
    links: dict[LinkKey, int],
    *,
    site: str = "lille",
    radio: str = "ieee802154",
    start: str = "2026-12-04T22:00:12Z",
    channels: tuple[int, ...] = (26,),
    powers: tuple[int, ...] = (3,),
    positions: dict[str, tuple[str, str, str]] | None = None,
    silent: tuple[str, ...] = (),
    unread: tuple[str, ...] = (),
    rounds: tuple[tuple[int, int], ...] | None = None,
    rssi: dict[LinkKey, int] | None = None,
) -> Path:
    """Writes the files of a measure.

    :param nodes: status of each node of the campaign
    :param links: frames received per link, of the 50 sent
    :param positions: position of the nodes that are not at the default one
    :param silent: measured nodes that sent no frame
    :param unread: measured nodes whose counts were not read
    :param rounds: configurations whose round was run, all by default
    :param rssi: signal strength of the links that are not at -60 dBm
    """
    directory.mkdir(parents=True, exist_ok=True)
    measured = [name for name, status in nodes.items() if status == "measured"]
    configurations = rounds or tuple(
        (channel, power) for channel in channels for power in powers
    )
    description: dict[str, Any] = {
        "site": site,
        "radio": radio,
        "start": start,
        "stop": start,
        "experiment": 1234,
        "tool": "2.0.0",
        "frame_size": 50,
        "frames": SENT,
        "channels": list(channels),
        "powers": list(powers),
        "default": {"channel": channels[-1], "power": max(powers)},
        "complete": len(configurations) == len(channels) * len(powers),
        "candidates": len(nodes),
        "measured": len(measured),
    }
    (directory / MEASURE_FILE).write_text(json.dumps(description))

    with open(directory / NODES_FILE, "w", newline="") as nodes_file:
        writer = csv.writer(nodes_file, lineterminator="\n")
        writer.writerow(NODES_COLUMNS)
        for name, status in nodes.items():
            position = (positions or {}).get(name, POSITION)
            writer.writerow((name, "m3:at86rf231", *position, status))

    with open(directory / ROUNDS_FILE, "w", newline="") as rounds_file:
        writer = csv.writer(rounds_file, lineterminator="\n")
        writer.writerow(ROUNDS_COLUMNS)
        for channel, power in configurations:
            for name in measured:
                sent = 0 if name in silent else SENT
                writer.writerow(
                    (name, channel, power, sent, int(name not in unread), 0)
                )

    with gzip.open(directory / LINKS_FILE, "wt", newline="") as links_file:
        writer = csv.writer(links_file, lineterminator="\n")
        writer.writerow(LINKS_COLUMNS)
        for (tx, rx, channel, power), received in links.items():
            value = (rssi or {}).get((tx, rx, channel, power), -60)
            writer.writerow(
                (tx, rx, channel, power, SENT, received)
                + (f"{value}.0", "0.0", value, value, "255.0")
            )
    return directory


def write_csv(path: Path, rows: list[list[Any]]) -> None:
    """Writes the lines of a CSV file of a measure, compressed when it is the
    links file."""
    opener = gzip.open if path.name == LINKS_FILE else open
    with opener(path, "wt", newline="") as csv_file:
        csv.writer(csv_file, lineterminator="\n").writerows(rows)
