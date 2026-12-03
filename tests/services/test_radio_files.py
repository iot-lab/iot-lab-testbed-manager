# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Checks of the files of a radio measure."""

import json
from pathlib import Path

import pytest

from app.services.radio_files import (
    LINKS_COLUMNS,
    LINKS_FILE,
    MEASURE_FILE,
    NODES_COLUMNS,
    NODES_FILE,
    ROUNDS_COLUMNS,
    ROUNDS_FILE,
    RadioFormatError,
    check_measure,
    iter_links,
)
from tests.radio_helpers import write_csv, write_measure

NODES = {"m3-1": "measured", "m3-2": "measured", "m3-3": "no_answer"}
LINKS = {("m3-1", "m3-2", 26, 3): 50, ("m3-2", "m3-1", 26, 3): 25}
LINK = ["m3-1", "m3-2", 26, 3, 50, 50, "-60.0", "0.0", -60, -60, "255.0"]


@pytest.fixture
def measure(tmp_path: Path) -> Path:
    return write_measure(tmp_path, NODES, LINKS)


def check(directory: Path) -> None:
    check_measure(directory, "lille", "ieee802154")


def test_content_of_a_measure(tmp_path: Path) -> None:
    write_measure(
        tmp_path,
        {**NODES, "m3-4": "measured"},
        {**LINKS, ("m3-1", "m3-2", 11, 3): 10},
        channels=(11, 26),
    )
    content = check_measure(tmp_path, "lille", "ieee802154")

    assert content.description.start == "2026-12-04T22:00:12Z"
    assert list(content.nodes) == ["m3-1", "m3-2", "m3-3", "m3-4"]
    assert content.nodes["m3-3"].status == "no_answer"
    assert content.nodes["m3-1"].position == ("1.0", "2.0", "0.5")
    assert content.measured == ["m3-1", "m3-2", "m3-4"]
    assert content.configurations == {(11, 3), (26, 3)}
    assert dict(content.links) == {(26, 3): 2, (11, 3): 1}
    assert content.heard == {"m3-1", "m3-2"}
    assert content.hearing == {"m3-1", "m3-2"}


def test_measure_of_another_site_or_radio(measure: Path) -> None:
    with pytest.raises(RadioFormatError, match="measure of ieee802154 on lille"):
        check_measure(measure, "paris", "ieee802154")
    with pytest.raises(RadioFormatError, match="measure of ieee802154 on lille"):
        check_measure(measure, "lille", "ble")


@pytest.mark.parametrize(
    "change, message",
    [
        ({"start": "yesterday"}, "measure.json: start: Value error"),
        ({"channels": []}, "measure.json: channels: List should have at least 1 item"),
        ({"radio": "lora"}, "measure.json: radio: Input should be"),
        ({"frames": 0}, "measure.json: frames: Input should be greater than 0"),
        (
            {"candidates": 7},
            "measure.json: candidates and measured differ from nodes.csv",
        ),
        (
            {"measured": 3},
            "measure.json: candidates and measured differ from nodes.csv",
        ),
    ],
)
def test_wrong_description(measure: Path, change: dict, message: str) -> None:
    description = json.loads((measure / MEASURE_FILE).read_text())
    (measure / MEASURE_FILE).write_text(json.dumps({**description, **change}))

    with pytest.raises(RadioFormatError, match=message):
        check(measure)


def test_description_that_is_not_json(measure: Path) -> None:
    (measure / MEASURE_FILE).write_text("not json")

    with pytest.raises(RadioFormatError, match="measure.json: "):
        check(measure)


@pytest.mark.parametrize(
    "rows, message",
    [
        (
            [["node", "status"]],
            "nodes.csv: the columns must be node,archi,x,y,z,status",
        ),
        ([NODES_COLUMNS, ["m3-1", "m3"]], "nodes.csv line 2: 6 values expected"),
        (
            [NODES_COLUMNS, ["../m3", "m3", "1", "2", "3", "measured"]],
            "invalid node ../m3",
        ),
        (
            [NODES_COLUMNS, *[["m3-1", "m3", "1", "2", "3", "measured"]] * 2],
            "nodes.csv: invalid node m3-1",
        ),
        ([NODES_COLUMNS, ["m3-1", "m3", "1", "2", "3", "busy"]], "invalid status busy"),
    ],
)
def test_wrong_nodes(measure: Path, rows: list, message: str) -> None:
    write_csv(measure / NODES_FILE, rows)

    with pytest.raises(RadioFormatError, match=message):
        check(measure)


@pytest.mark.parametrize(
    "rows, message",
    [
        ([["node"]], "rounds.csv: the columns must be"),
        (
            [ROUNDS_COLUMNS, ["m3-1", "x", 3, 50, 1, 0]],
            "rounds.csv line 2: invalid literal",
        ),
        ([ROUNDS_COLUMNS, ["m3-1", 26, 3, 50, "yes", 0]], "rounds.csv line 2: 'yes'"),
        (
            [ROUNDS_COLUMNS, ["m3-1", 26, 3, -1, 1, 0]],
            "rounds.csv line 2: invalid values",
        ),
        (
            [ROUNDS_COLUMNS, *[["m3-1", 26, 3, 50, 1, 0]] * 2],
            "rounds.csv line 3: invalid values",
        ),
        (
            [ROUNDS_COLUMNS, ["m3-9", 26, 3, 50, 1, 0]],
            "rounds.csv: unknown node or configuration: m3-9, channel 26, power 3",
        ),
        (
            [ROUNDS_COLUMNS, ["m3-1", 11, 3, 50, 1, 0]],
            "rounds.csv: unknown node or configuration: m3-1, channel 11, power 3",
        ),
    ],
)
def test_wrong_rounds(measure: Path, rows: list, message: str) -> None:
    write_csv(measure / ROUNDS_FILE, rows)

    with pytest.raises(RadioFormatError, match=message):
        check(measure)


@pytest.mark.parametrize(
    "change, message",
    [
        ({1: "m3-1"}, "nodes without a round in this configuration"),
        ({0: "m3-3"}, "nodes without a round in this configuration"),
        ({2: 11}, "nodes without a round in this configuration"),
        ({4: 40}, "sent is not what the sender sent in the round"),
        ({5: 0}, "received must be between 1 and sent"),
        ({5: 51}, "received must be between 1 and sent"),
        ({8: -50}, "invalid RSSI"),
        ({6: "-70.0"}, "invalid RSSI"),
        ({7: "-1.0"}, "invalid RSSI"),
        ({9: 200}, "invalid RSSI"),
        ({10: "300.0"}, "invalid LQI"),
        ({5: "many"}, "links.csv.gz line 2: invalid literal"),
    ],
)
def test_wrong_link(measure: Path, change: dict[int, object], message: str) -> None:
    link = [change.get(index, value) for index, value in enumerate(LINK)]
    write_csv(measure / LINKS_FILE, [LINKS_COLUMNS, link])

    with pytest.raises(RadioFormatError, match=message):
        check(measure)


def test_link_to_a_node_that_was_not_read(tmp_path: Path) -> None:
    write_measure(tmp_path, NODES, LINKS, unread=("m3-1",))

    with pytest.raises(
        RadioFormatError,
        match="links.csv.gz line 3: the counts of the receiver were not read",
    ):
        check(tmp_path)


def test_link_from_a_node_that_sent_nothing(tmp_path: Path) -> None:
    write_measure(tmp_path, NODES, LINKS, silent=("m3-1",))

    with pytest.raises(RadioFormatError, match="links.csv.gz line 2: sent is not"):
        check(tmp_path)


def test_link_without_quality(measure: Path) -> None:
    write_csv(measure / LINKS_FILE, [LINKS_COLUMNS, [*LINK[:10], ""]])

    check(measure)
    assert next(iter_links(measure / LINKS_FILE)).lqi_mean is None


def test_links_that_are_not_compressed(measure: Path) -> None:
    (measure / LINKS_FILE).write_text(",".join(LINKS_COLUMNS) + "\n")

    with pytest.raises(RadioFormatError, match="links.csv.gz: "):
        check(measure)


def test_links_with_wrong_columns(measure: Path) -> None:
    write_csv(measure / LINKS_FILE, [["tx", "rx"]])

    with pytest.raises(
        RadioFormatError, match="links.csv.gz: the columns must be tx,rx"
    ):
        check(measure)
