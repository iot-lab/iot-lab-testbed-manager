# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The current view of the radio links: built from measures, then read."""

from pathlib import Path

import pytest

from app.schemas.radio import measure_id
from app.services import radio_view
from app.services.radio_files import MEASURE_FILE, read_description
from app.services.radio_view import (
    PublishedMeasure,
    RadioView,
    build_view,
    read_summary,
)
from tests.radio_helpers import LinkKey, write_measure

LAST = "2026-12-04T22:00:12Z"
MONTH_BEFORE = "2026-11-06T22:00:05Z"
LONG_BEFORE = "2026-09-04T22:00:00Z"

MEASURED = {"m3-1": "measured", "m3-2": "measured", "m3-3": "measured"}


def published(
    directory: Path, nodes: dict[str, str], links: dict[LinkKey, int], **args
) -> PublishedMeasure:
    """A published measure written under a directory."""
    start = args.get("start", LAST)
    files = write_measure(directory / measure_id(start), nodes, links, **args)
    return PublishedMeasure(files.name, files, read_description(files / MEASURE_FILE))


def view_links(directory: Path, channel: int = 26, power: int = 3, **args) -> dict:
    """Frames received and measure of the links of a configuration."""
    view = RadioView(directory)
    try:
        rows, _ = view.links(channel, power, **args)
    finally:
        view.close()
    return {(row[0], row[1]): (row[3], row[9]) for row in rows}


def view_nodes(directory: Path, channel: int = 26, power: int = 3) -> dict:
    view = RadioView(directory)
    try:
        return {row[0]: row[4] for row in view.nodes(channel, power)}
    finally:
        view.close()


def test_view_of_one_measure(tmp_path: Path) -> None:
    last = published(
        tmp_path,
        {**MEASURED, "m3-4": "no_answer"},
        {("m3-1", "m3-2", 26, 3): 50, ("m3-2", "m3-1", 26, 3): 25},
        positions={"m3-2": ("4.0", "5.0", "6.0")},
    )
    summary = build_view(tmp_path, [last], 8)

    assert summary == read_summary(tmp_path)
    assert summary == {
        "measure": "20261204T220012Z",
        "date": LAST,
        "oldest": LAST,
        "channels": [26],
        "powers": [3],
        "default": {"channel": 26, "power": 3},
        "candidates": 4,
        "measured": 3,
        "links": 2,
    }
    assert view_links(tmp_path) == {
        ("m3-1", "m3-2"): (50, "20261204T220012Z"),
        ("m3-2", "m3-1"): (25, "20261204T220012Z"),
    }
    assert view_nodes(tmp_path) == {
        "m3-1": LAST,
        "m3-2": LAST,
        "m3-3": LAST,
        "m3-4": None,
    }
    view = RadioView(tmp_path)
    assert view.nodes(26, 3, {"m3-2"}) == [("m3-2", "4.0", "5.0", "6.0", LAST)]
    view.close()
    assert not (tmp_path / "current.sqlite.tmp").exists()


def test_node_missing_in_the_last_measure_keeps_its_links(tmp_path: Path) -> None:
    before = published(
        tmp_path,
        MEASURED,
        {
            ("m3-1", "m3-2", 26, 3): 40,
            ("m3-1", "m3-3", 26, 3): 30,
            ("m3-3", "m3-2", 26, 3): 20,
        },
        start=MONTH_BEFORE,
    )
    last = published(
        tmp_path,
        {"m3-1": "measured", "m3-2": "measured", "m3-3": "no_answer"},
        {("m3-2", "m3-1", 26, 3): 50},
    )
    summary = build_view(tmp_path, [last, before], 8)

    # m3-1 to m3-2 was measured again and has no link any more; the links of
    # m3-3, missing in the last measure, are those of the month before
    assert view_links(tmp_path) == {
        ("m3-2", "m3-1"): (50, "20261204T220012Z"),
        ("m3-1", "m3-3"): (30, "20261106T220005Z"),
        ("m3-3", "m3-2"): (20, "20261106T220005Z"),
    }
    assert view_nodes(tmp_path) == {"m3-1": LAST, "m3-2": LAST, "m3-3": MONTH_BEFORE}
    assert (summary["oldest"], summary["measured"], summary["links"]) == (
        MONTH_BEFORE,
        3,
        3,
    )


def test_node_that_did_not_send_keeps_its_links_as_a_sender(tmp_path: Path) -> None:
    before = published(
        tmp_path,
        MEASURED,
        {("m3-1", "m3-2", 26, 3): 40, ("m3-2", "m3-1", 26, 3): 45},
        start=MONTH_BEFORE,
    )
    last = published(
        tmp_path, MEASURED, {("m3-2", "m3-1", 26, 3): 50}, silent=("m3-1",)
    )
    build_view(tmp_path, [last, before], 8)

    assert view_links(tmp_path) == {
        ("m3-2", "m3-1"): (50, "20261204T220012Z"),
        ("m3-1", "m3-2"): (40, "20261106T220005Z"),
    }


def test_measure_too_old_does_not_complete_the_last_one(tmp_path: Path) -> None:
    old = published(
        tmp_path, MEASURED, {("m3-1", "m3-3", 26, 3): 30}, start=LONG_BEFORE
    )
    last = published(
        tmp_path,
        {"m3-1": "measured", "m3-2": "measured", "m3-3": "no_answer"},
        {("m3-2", "m3-1", 26, 3): 50},
    )
    summary = build_view(tmp_path, [last, old], 8)

    assert view_links(tmp_path) == {("m3-2", "m3-1"): (50, "20261204T220012Z")}
    assert view_nodes(tmp_path)["m3-3"] is None
    assert summary["oldest"] == LAST

    build_view(tmp_path, [last, old], 14)
    assert ("m3-1", "m3-3") in view_links(tmp_path)


def test_node_that_moved_loses_its_old_links(tmp_path: Path) -> None:
    before = published(
        tmp_path,
        MEASURED,
        {("m3-1", "m3-3", 26, 3): 30, ("m3-2", "m3-3", 26, 3): 35},
        start=MONTH_BEFORE,
    )
    last = published(
        tmp_path,
        {"m3-1": "measured", "m3-2": "measured", "m3-3": "no_answer"},
        {},
        positions={"m3-3": ("9.0", "9.0", "9.0")},
    )
    build_view(tmp_path, [last, before], 8)

    assert view_links(tmp_path) == {}
    assert view_nodes(tmp_path)["m3-3"] is None


def test_node_removed_from_the_site_is_not_in_the_view(tmp_path: Path) -> None:
    before = published(
        tmp_path, MEASURED, {("m3-1", "m3-3", 26, 3): 30}, start=MONTH_BEFORE
    )
    last = published(tmp_path, {"m3-1": "measured", "m3-2": "measured"}, {})
    summary = build_view(tmp_path, [last, before], 8)

    assert view_links(tmp_path) == {}
    assert list(view_nodes(tmp_path)) == ["m3-1", "m3-2"]
    assert summary["candidates"] == 2


def test_round_not_run_in_the_last_measure_comes_from_the_one_before(
    tmp_path: Path,
) -> None:
    before = published(
        tmp_path,
        MEASURED,
        {("m3-1", "m3-2", 11, 3): 30, ("m3-1", "m3-2", 26, 3): 35},
        start=MONTH_BEFORE,
        channels=(11, 26),
    )
    last = published(
        tmp_path,
        MEASURED,
        {("m3-1", "m3-2", 11, 3): 50},
        channels=(11, 26),
        rounds=((11, 3),),
    )
    summary = build_view(tmp_path, [last, before], 8)

    assert view_links(tmp_path, channel=11) == {
        ("m3-1", "m3-2"): (50, "20261204T220012Z")
    }
    assert view_links(tmp_path, channel=26) == {
        ("m3-1", "m3-2"): (35, "20261106T220005Z")
    }
    assert view_nodes(tmp_path, channel=26)["m3-1"] == MONTH_BEFORE
    assert summary["channels"] == [11, 26]


def test_no_measure_removes_the_view(tmp_path: Path) -> None:
    build_view(tmp_path, [published(tmp_path, MEASURED, {})], 8)
    assert read_summary(tmp_path) is not None

    assert build_view(tmp_path, [], 8) is None
    assert read_summary(tmp_path) is None
    with pytest.raises(FileNotFoundError, match="No radio measure"):
        RadioView(tmp_path)


@pytest.fixture
def directory(tmp_path: Path) -> Path:
    """A view of four nodes with links of several qualities."""
    links = {
        ("m3-1", "m3-2", 26, 3): 50,
        ("m3-2", "m3-1", 26, 3): 45,
        ("m3-1", "m3-3", 26, 3): 20,
        ("m3-3", "m3-1", 26, 3): 5,
        ("m3-2", "m3-3", 26, 3): 50,
        ("m3-1", "m3-2", 26, -17): 10,
    }
    rssi = {("m3-1", "m3-3", 26, 3): -85, ("m3-3", "m3-1", 26, 3): -90}
    last = published(
        tmp_path, {**MEASURED, "m3-4": "measured"}, links, powers=(-17, 3), rssi=rssi
    )
    build_view(tmp_path, [last], 8)
    return tmp_path


def test_links_of_a_configuration(directory: Path) -> None:
    assert set(view_links(directory)) == {
        ("m3-1", "m3-2"),
        ("m3-2", "m3-1"),
        ("m3-1", "m3-3"),
        ("m3-3", "m3-1"),
        ("m3-2", "m3-3"),
    }
    assert set(view_links(directory, power=-17)) == {("m3-1", "m3-2")}
    assert view_links(directory, channel=11) == {}


def test_links_of_a_node(directory: Path) -> None:
    assert set(view_links(directory, node="m3-3")) == {
        ("m3-1", "m3-3"),
        ("m3-3", "m3-1"),
        ("m3-2", "m3-3"),
    }
    assert view_links(directory, node="m3-4") == {}


def test_links_inside_a_set_of_nodes(directory: Path) -> None:
    assert set(view_links(directory, nodes=["m3-1", "m3-3", "m3-4"])) == {
        ("m3-1", "m3-3"),
        ("m3-3", "m3-1"),
    }


def test_links_above_a_threshold(directory: Path) -> None:
    assert set(view_links(directory, min_prr=0.9)) == {
        ("m3-1", "m3-2"),
        ("m3-2", "m3-1"),
        ("m3-2", "m3-3"),
    }
    assert set(view_links(directory, min_rssi=-86)) == {
        ("m3-1", "m3-2"),
        ("m3-2", "m3-1"),
        ("m3-1", "m3-3"),
        ("m3-2", "m3-3"),
    }
    assert set(view_links(directory, node="m3-1", min_prr=0.9)) == {
        ("m3-1", "m3-2"),
        ("m3-2", "m3-1"),
    }


def test_values_of_a_link(directory: Path) -> None:
    view = RadioView(directory)
    rows, truncated = view.links(26, 3, nodes=["m3-1", "m3-3"], min_prr=0.2)
    view.close()

    assert rows == [
        ("m3-1", "m3-3", 50, 20, -85.0, 0.0, -85, -85, 255.0, "20261204T220012Z")
    ]
    assert not truncated


def test_links_cut_at_the_limit(
    directory: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(radio_view, "LINKS_LIMIT", 2)
    view = RadioView(directory)
    rows, truncated = view.links(26, 3)
    exact, not_truncated = view.links(26, 3, node="m3-2", min_prr=0.95)
    view.close()

    assert (len(rows), truncated) == (2, True)
    assert (len(exact), not_truncated) == (2, False)


def test_neighbors(directory: Path) -> None:
    view = RadioView(directory)
    everyone = view.neighbors(26, 3, 0.0)
    good = view.neighbors(26, 3, 0.9)
    view.close()

    # node: (nodes it hears, nodes hearing it)
    assert everyone == {"m3-1": (2, 2), "m3-2": (1, 2), "m3-3": (2, 1)}
    assert good == {"m3-1": (1, 1), "m3-2": (1, 2), "m3-3": (1, 0)}
