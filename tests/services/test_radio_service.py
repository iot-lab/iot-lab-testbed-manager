# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Radio measures: upload checks, states, view, retention."""

import asyncio
import json
import tarfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core.config import get_settings
from app.schemas.radio import MeasureState
from app.services.radio_files import LINKS_COLUMNS, LINKS_FILE, RadioFormatError
from app.services.radio_service import RadioService
from tests.radio_helpers import LinkKey, write_csv, write_measure

KNOWN = {f"m3-{index}" for index in range(1, 21)}
MEASURED = {"m3-1": "measured", "m3-2": "measured", "m3-3": "measured"}
LINKS = {("m3-1", "m3-2", 26, 3): 50, ("m3-2", "m3-1", 26, 3): 25}

DECEMBER = "2026-12-04T22:00:12Z"
JANUARY = "2027-01-01T22:00:03Z"
FEBRUARY = "2027-02-05T22:00:09Z"


@pytest.fixture
def service(tmp_path: Path) -> RadioService:
    settings = get_settings().model_copy(update={"radio_path": str(tmp_path)})
    return RadioService(MagicMock(), settings)


def upload(
    service: RadioService,
    nodes: dict[str, str] = MEASURED,
    links: dict[LinkKey, int] = LINKS,
    **args,
) -> dict:
    """Uploads a measure and builds the view when it is published."""
    site = args.get("site", "lille")
    directory = service.new_upload(site, "ieee802154")
    write_measure(directory, nodes, links, **args)
    measure, _ = service.store(site, "ieee802154", directory, "radiomap", KNOWN)
    if measure["state"] == MeasureState.published:
        service.rebuild(site, "ieee802154")
    return measure


def many_links(count: int, channel: int = 26) -> dict[LinkKey, int]:
    """Links from m3-1 to a number of nodes."""
    return {("m3-1", f"m3-{index}", channel, 3): 50 for index in range(2, count + 2)}


def many_nodes(count: int) -> dict[str, str]:
    return {f"m3-{index}": "measured" for index in range(1, count + 2)}


def test_measure_that_passes_the_checks_is_published(
    service: RadioService, tmp_path: Path
) -> None:
    measure = upload(service)

    assert measure == {
        "id": "20261204T220012Z",
        "state": "published",
        "checks": [{"name": "measured", "ok": True, "detail": "3 of 3 nodes measured"}],
    }
    directory = tmp_path / "lille" / "ieee802154"
    assert sorted(path.name for path in directory.iterdir()) == [
        "current.json",
        "current.sqlite",
        "measures",
    ]
    assert sorted(
        path.name for path in (directory / "measures" / measure["id"]).iterdir()
    ) == [
        "links.csv.gz",
        "measure.json",
        "nodes.csv",
        "rounds.csv",
        "state.json",
    ]
    state = json.loads(
        (directory / "measures" / measure["id"] / "state.json").read_text()
    )
    assert (state["state"], state["by"], state["links"]) == (
        "published",
        "radiomap",
        {"26/3": 2},
    )


def test_measures_under_the_experiments_by_default(tmp_path: Path) -> None:
    settings = get_settings().model_copy(
        update={"experiments_home_path": str(tmp_path)}
    )
    service = RadioService(MagicMock(), settings)

    assert service.directory("lille", "ble") == tmp_path / "radio" / "lille" / "ble"


@pytest.mark.parametrize(
    "site, radio", [("../etc", "ble"), ("lille", "lora"), ("", "ble")]
)
def test_names_that_are_not_a_site_or_a_radio(
    service: RadioService, site: str, radio: str
) -> None:
    with pytest.raises(ValueError, match="Invalid site or radio"):
        service.directory(site, radio)


def test_wrong_files_are_refused_and_removed(
    service: RadioService, tmp_path: Path
) -> None:
    directory = service.new_upload("lille", "ieee802154")
    write_measure(directory, MEASURED, LINKS)
    write_csv(directory / LINKS_FILE, [LINKS_COLUMNS, ["m3-1"]])

    with pytest.raises(RadioFormatError, match="links.csv.gz line 2"):
        service.store("lille", "ieee802154", directory, "radiomap", KNOWN)
    assert list((tmp_path / "lille" / "ieee802154" / "measures").iterdir()) == []


def test_nodes_unknown_on_the_site_are_refused(service: RadioService) -> None:
    directory = service.new_upload("lille", "ieee802154")
    write_measure(directory, {**MEASURED, "m3-99": "no_answer"}, LINKS)

    with pytest.raises(
        RadioFormatError, match="nodes.csv: nodes unknown on lille: m3-99"
    ):
        service.store("lille", "ieee802154", directory, "radiomap", KNOWN)
    assert not directory.exists()


def test_measure_uploaded_twice(service: RadioService) -> None:
    upload(service)

    with pytest.raises(
        FileExistsError, match="Measure 20261204T220012Z already uploaded"
    ):
        upload(service)
    assert len(service.measures("lille", "ieee802154")) == 1


def test_too_few_nodes_measured_makes_a_draft(service: RadioService) -> None:
    nodes = {"m3-1": "measured", "m3-2": "no_answer", "m3-3": "deploy_failed"}
    measure = upload(service, nodes, {})

    assert measure["state"] == "draft"
    assert measure["checks"] == [
        {"name": "measured", "ok": False, "detail": "1 of 3 nodes measured"}
    ]
    assert service.summaries() == []


def test_half_of_the_links_lost_makes_a_draft(service: RadioService) -> None:
    upload(service, many_nodes(12), many_links(12))
    measure = upload(service, many_nodes(12), many_links(5), start=JANUARY)

    assert measure["state"] == "draft"
    assert measure["checks"][1] == {
        "name": "links",
        "ok": False,
        "detail": "channel 26 power 3: 5 links, 12 before",
    }
    assert service.summaries()[0]["measure"] == "20261204T220012Z"


def test_links_compared_with_the_last_published_measure(service: RadioService) -> None:
    upload(service, many_nodes(12), many_links(12))
    measure = upload(service, many_nodes(12), many_links(6), start=JANUARY)

    assert measure["state"] == "published"
    assert measure["checks"][1] == {
        "name": "links",
        "ok": True,
        "detail": "compared with the measure 20261204T220012Z",
    }


def test_rounds_that_were_not_run_are_not_compared(service: RadioService) -> None:
    links = {**many_links(12, 11), **many_links(12, 26)}
    upload(service, many_nodes(12), links, channels=(11, 26))
    measure = upload(
        service,
        many_nodes(12),
        many_links(12, 11),
        start=JANUARY,
        channels=(11, 26),
        rounds=((11, 3),),
    )

    assert measure["state"] == "published"


def test_few_links_are_not_compared(service: RadioService) -> None:
    upload(service)
    measure = upload(service, MEASURED, {}, start=JANUARY)

    assert measure["state"] == "published"


def test_summaries(service: RadioService) -> None:
    upload(service)
    upload(service, start=JANUARY, site="paris")

    assert [(s["site"], s["radio"], s["measure"]) for s in service.summaries()] == [
        ("lille", "ieee802154", "20261204T220012Z"),
        ("paris", "ieee802154", "20270101T220003Z"),
    ]
    assert [s["site"] for s in service.summaries("paris")] == ["paris"]
    assert service.summaries("grenoble") == []


def test_links_of_the_default_configuration(service: RadioService) -> None:
    upload(service, powers=(-17, 3))
    links = service.links("lille", "ieee802154", node="m3-2")

    assert links["configuration"] == {"channel": 26, "power": 3}
    assert links["site"] == "lille"
    assert not links["truncated"]
    assert links["nodes"] == [
        {
            "node": name,
            "network_address": f"{name}.lille.iot-lab.info",
            "x": "1.0",
            "y": "2.0",
            "z": "0.5",
            "measured": DECEMBER,
        }
        for name in ("m3-1", "m3-2")
    ]
    assert links["items"][0] == {
        "tx": "m3-2",
        "rx": "m3-1",
        "sent": 50,
        "received": 25,
        "prr": 0.5,
        "rssi": -60.0,
        "rssi_std": 0.0,
        "rssi_min": -60,
        "rssi_max": -60,
        "lqi": 255.0,
        "measure": "20261204T220012Z",
    }


def test_links_of_a_set_and_of_everything(service: RadioService) -> None:
    upload(service)

    inside = service.links("lille", "ieee802154", nodes=["m3-1", "m3-3"])
    assert (inside["items"], [node["node"] for node in inside["nodes"]]) == (
        [],
        ["m3-1", "m3-3"],
    )
    everything = service.links("lille", "ieee802154", min_prr=0.9)
    assert len(everything["items"]) == 1
    assert len(everything["nodes"]) == 3


def test_configuration_that_was_not_measured(service: RadioService) -> None:
    upload(service)

    with pytest.raises(
        ValueError, match="Configuration not measured: channel 11, power 3"
    ):
        service.links("lille", "ieee802154", channel=11)
    with pytest.raises(FileNotFoundError, match="No radio measure of ble on lille"):
        service.links("lille", "ble")


def test_neighbors(service: RadioService) -> None:
    upload(service)
    neighbors = service.neighbors("lille", "ieee802154", min_prr=0.9)

    assert neighbors["configuration"] == {"channel": 26, "power": 3}
    assert [
        (n["node"], n["hears"], n["heard_by"], n["measured"])
        for n in neighbors["items"]
    ] == [
        ("m3-1", 0, 1, DECEMBER),
        ("m3-2", 1, 0, DECEMBER),
        ("m3-3", 0, 0, DECEMBER),
    ]


def test_measures_and_their_details(service: RadioService) -> None:
    upload(service)
    upload(
        service,
        {"m3-1": "measured", "m3-2": "no_answer", "m3-3": "no_answer"},
        {},
        start=JANUARY,
    )

    measures = service.measures("lille", "ieee802154")
    assert [(m["id"], m["state"], m["links"], m["measured"]) for m in measures] == [
        ("20270101T220003Z", "draft", 0, 1),
        ("20261204T220012Z", "published", 2, 3),
    ]
    details = service.measure("lille", "ieee802154", "20270101T220003Z")
    assert details["state"] == "draft"
    assert details["measure"]["start"] == JANUARY
    assert details["nodes"][1] == {
        "node": "m3-2",
        "archi": "m3:at86rf231",
        "x": "1.0",
        "y": "2.0",
        "z": "0.5",
        "status": "no_answer",
    }
    assert service.measures("paris", "ieee802154") == []


@pytest.mark.parametrize("measure", ["20270101T220003Z", "../../etc"])
def test_measure_that_does_not_exist(service: RadioService, measure: str) -> None:
    upload(service)

    with pytest.raises((FileNotFoundError, ValueError)):
        service.measure("lille", "ieee802154", measure)


def test_archive_of_a_measure(service: RadioService) -> None:
    upload(service)
    archive, name = service.archive("lille", "ieee802154", "20261204T220012Z")

    assert name == "radio-lille-ieee802154-20261204T220012Z.tar"
    with tarfile.open(archive) as tar:
        assert tar.getnames() == [
            "20261204T220012Z/measure.json",
            "20261204T220012Z/nodes.csv",
            "20261204T220012Z/rounds.csv",
            "20261204T220012Z/links.csv.gz",
        ]
        # a public download: nothing of the account of the server in it
        owners = {(m.uid, m.gid, m.uname, m.gname, m.mode) for m in tar.getmembers()}
        assert owners == {(0, 0, "", "", 0o644)}
        description = tar.extractfile("20261204T220012Z/measure.json")
        assert description is not None
        assert json.loads(description.read())["site"] == "lille"
    archive.unlink()


def test_draft_published_by_an_admin(service: RadioService) -> None:
    upload(service)
    draft = upload(
        service,
        {"m3-1": "measured", "m3-2": "no_answer", "m3-3": "no_answer"},
        {},
        start=JANUARY,
    )

    measure = service.set_state(
        "lille", "ieee802154", draft["id"], MeasureState.published, "admin"
    )
    service.rebuild("lille", "ieee802154")

    assert (measure["state"], measure["checks"][0]["ok"]) == ("published", False)
    summary = service.summaries()[0]
    assert (summary["measure"], summary["oldest"]) == ("20270101T220003Z", DECEMBER)
    links = service.links("lille", "ieee802154")
    assert {item["measure"] for item in links["items"]} == {"20261204T220012Z"}


def test_published_measure_rejected_or_removed(service: RadioService) -> None:
    upload(service)
    upload(service, start=JANUARY)

    service.set_state(
        "lille", "ieee802154", "20270101T220003Z", MeasureState.rejected, "admin"
    )
    service.rebuild("lille", "ieee802154")
    assert service.summaries()[0]["measure"] == "20261204T220012Z"

    service.delete("lille", "ieee802154", "20261204T220012Z")
    service.rebuild("lille", "ieee802154")
    assert service.summaries() == []
    assert [m["id"] for m in service.measures("lille", "ieee802154")] == [
        "20270101T220003Z"
    ]


def test_old_measures_are_removed(tmp_path: Path) -> None:
    settings = get_settings().model_copy(
        update={"radio_path": str(tmp_path), "radio_keep_months": 1}
    )
    service = RadioService(MagicMock(), settings)
    upload(service, start="2026-12-18T22:00:00Z")
    upload(service, start="2027-01-08T22:00:03Z")
    assert len(service.measures("lille", "ieee802154")) == 2

    upload(service, start=FEBRUARY)

    assert [m["id"] for m in service.measures("lille", "ieee802154")] == [
        "20270205T220009Z",
        "20270108T220003Z",
    ]


def test_measure_the_view_cannot_be_built_with_goes_back_to_draft(
    service: RadioService,
) -> None:
    upload(service)
    directory = service.new_upload("lille", "ieee802154")
    write_measure(directory, MEASURED, LINKS, start=JANUARY)
    link = ["m3-1", "m3-2", 26, 3, 50, 50, "-60.0", "0.0", -60, -60, "255.0"]
    write_csv(directory / LINKS_FILE, [LINKS_COLUMNS, link, link])
    measure, _ = service.store("lille", "ieee802154", directory, "radiomap", KNOWN)
    assert measure["state"] == "published"

    service.rebuild("lille", "ieee802154")

    measures = service.measures("lille", "ieee802154")
    assert [(m["id"], m["state"]) for m in measures] == [
        ("20270101T220003Z", "draft"),
        ("20261204T220012Z", "published"),
    ]
    assert measures[0]["checks"][-1]["name"] == "view"
    assert service.summaries()[0]["measure"] == "20261204T220012Z"


def test_known_nodes_of_a_site(service: RadioService) -> None:
    service._oar.get_nodes_properties_by_na = AsyncMock(
        return_value={
            "m3-1.lille.iot-lab.info": {},
            "a8-2.lille.iot-lab.info": {},
            "m3-1.paris.iot-lab.info": {},
        }
    )

    assert asyncio.run(service.known_nodes("lille")) == {"m3-1", "a8-2"}
    assert asyncio.run(service.known_nodes("grenoble")) == set()


def test_report_to_the_admins(service: RadioService) -> None:
    nodes = {**MEASURED, "m3-4": "no_answer"}
    directory = service.new_upload("lille", "ieee802154")
    write_measure(directory, nodes, LINKS)
    measure, content = service.store(
        "lille", "ieee802154", directory, "radiomap", KNOWN
    )

    subject, body = service.report("lille", "ieee802154", measure, content)

    assert subject == "[IoT-LAB] radio measure of ieee802154 on lille: published"
    assert body == (
        "Radio measure 20261204T220012Z of ieee802154 on lille: published\n"
        "\n"
        "Nodes measured: 3 of 4\n"
        "Links: 2 in 1 configurations\n"
        "\n"
        "Checks:\n"
        "- measured: ok, 3 of 4 nodes measured\n"
        "\n"
        "Nodes not measured: m3-4 (no_answer)\n"
        "\n"
        "Measured nodes heard by no node: m3-3\n"
        "\n"
        "Measured nodes hearing no node: m3-3\n"
    )
