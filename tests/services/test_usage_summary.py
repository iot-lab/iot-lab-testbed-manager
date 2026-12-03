# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests of the usage summary (statistics page of the web portal)."""

import json
from datetime import datetime
from pathlib import Path

import pytest

from app.services.country_continents import country_name
from app.services.usage_summary_service import (
    ALL_NODES,
    Experiment,
    UsageSummary,
    build_summary,
    build_summary_file,
    experiment_of,
    fleet_sizes,
    is_lab_experiment,
    months_before,
    node_archi,
    nodes_bucket,
)

NODES = [
    {"archi": "m3:at86rf231", "state": "Alive"},
    {"archi": "m3:at86rf231", "state": "Alive"},
    {"archi": "m3:at86rf231", "state": "Dead"},
    {"archi": "a8:at86rf231", "state": "Busy"},
    {"archi": "nrf52dk:ble", "state": "Dead"},
]


def job(
    exp_id: int, start: str, minutes: int, user: str, nodes: list[str], name: str = ""
) -> dict:
    return {
        "id": exp_id,
        "name": name,
        "user": user,
        "state": "Terminated",
        "nb_nodes": len(nodes),
        "effective_duration": minutes,
        "nodes": nodes,
        "start_date": start,
    }


M3_1 = "m3-1.grenoble.iot-lab.info"
M3_2 = "m3-2.grenoble.iot-lab.info"
A8_1 = "a8-1.saclay.iot-lab.info"
WSN = "wsn430-1.strasbourg.iot-lab.info"

JOBS = [
    # never started
    {"id": 1, "user": "alice", "nb_nodes": 2, "start_date": "1970-01-01T00:00:00Z"},
    # 2019, a board gone from the testbed
    job(2, "2019-03-01T10:00:00Z", 60, "alice", [WSN]),
    # 2025-09: lab exercise on 2 m3, 1 hour
    job(3, "2025-09-10T08:00:00Z", 60, "bob", [M3_1, M3_2], name="riot-shell"),
    # 2026-01: 1 a8 for 2 hours, from 23:00 UTC on Jan 31 (00:00 Paris Feb 1)
    job(4, "2026-01-31T23:00:00Z", 120, "carol", [A8_1]),
    # 2026-03-15 12:00 UTC: m3 + a8 for 30 minutes, the end of the data
    job(5, "2026-03-15T12:00:00Z", 30, "dave", [M3_1, A8_1]),
]

USERS = [
    {"login": "alice", "country": "France", "email": "alice@example.org"},
    {"login": "bob", "country": "United States", "email": "bob@example.org"},
    {"login": "carol", "country": "France", "email": "carol@example.org"},
    {"login": "dave", "country": "N/A", "email": "dave@example.org"},
]


@pytest.fixture
def stats_dir(tmp_path: Path) -> Path:
    (tmp_path / "users.json").write_text(json.dumps(USERS))
    (tmp_path / "experiments-offset.json").write_text(json.dumps([0, 1000]))
    # the second page repeats an experiment of the first one (paging)
    (tmp_path / "experiments-0.json").write_text(json.dumps(JOBS[:4]))
    (tmp_path / "experiments-1000.json").write_text(json.dumps(JOBS[3:]))
    return tmp_path


@pytest.fixture
def summary(stats_dir: Path) -> dict:
    return build_summary(stats_dir, NODES)


def pick(items: list[dict], **keys) -> dict:
    return next(i for i in items if all(i[k] == v for k, v in keys.items()))


class TestHelpers:
    def test_node_archi(self):
        assert node_archi("m3-12.grenoble.iot-lab.info") == "m3"
        assert node_archi("st-lrwan1-7.saclay.iot-lab.info") == "st-lrwan1"

    def test_months_before(self):
        end = datetime(2026, 3, 31, 12, 0)
        assert months_before(end, 6) == datetime(2025, 9, 28, 12, 0)
        assert months_before(end, 60) == datetime(2021, 3, 28, 12, 0)

    def test_nodes_bucket(self):
        assert nodes_bucket(1) == "1"
        assert nodes_bucket(5) == "2-5"
        assert nodes_bucket(201) == ">200"

    def test_is_lab_experiment(self):
        assert is_lab_experiment("riot-shell")
        assert is_lab_experiment("Hello_World")
        assert not is_lab_experiment("flash-test")
        assert not is_lab_experiment(None)

    def test_fleet_sizes(self):
        # the Dead nodes are not counted, their archi is kept
        assert fleet_sizes(NODES) == {"m3": 2, "a8": 1, "nrf52dk": 0, ALL_NODES: 3}

    def test_experiment_of_never_started(self):
        assert experiment_of(JOBS[0], {"m3"}) is None

    def test_country_name(self):
        assert country_name("United States") == "United States of America"
        assert country_name("Korea Sout") == "South Korea"
        assert country_name("france") == "France"
        assert country_name("N/A") is None
        assert country_name("To be defined") is None


class TestSummary:
    def test_document(self, summary):
        assert summary["version"] == 1
        assert summary["data_end"] == "2026-03-15T12:00:00Z"
        # the boards of the node list only, the most used of the last year first
        assert summary["archis"] == ["a8", "m3", "nrf52dk"]
        assert summary["fleet"] == {ALL_NODES: 3, "a8": 1, "m3": 2, "nrf52dk": 0}

    def test_no_personal_data(self, summary):
        text = json.dumps(summary)
        for user in USERS:
            assert user["login"] not in text
            assert user["email"] not in text

    def test_repeated_experiment_counted_once(self, summary):
        total = pick(summary["totals"], period="total", archi=ALL_NODES)
        assert total["nbexps"] == 4

    def test_totals(self, summary):
        m3 = pick(summary["totals"], period="total", archi="m3")
        assert (m3["nbexps"], m3["nbusers"], m3["nodes_max"]) == (2, 2, 2)
        assert m3["node_hours"] == 2.0 + 0.5
        last_6_months = pick(summary["totals"], period="last 6 months", archi=ALL_NODES)
        assert last_6_months["nbexps"] == 2  # 2025-09-15 to 2026-03-15
        assert (
            pick(summary["totals"], period="last 6 months", archi="a8")["nbexps"] == 2
        )

    def test_gone_board_only_in_all(self, summary):
        assert "wsn430" not in json.dumps(summary)
        assert pick(summary["users_per_year"], year=2019)["nbusers"] == 1

    def test_experiments_per_month(self, summary):
        months = summary["experiments_per_month"]
        assert months[0] == {"month": "2019-03", "nbexps": 1}
        assert months[-1] == {"month": "2026-03", "nbexps": 1}
        assert pick(months, month="2025-12")["nbexps"] == 0

    def test_users_per_year(self, summary):
        y2025 = pick(summary["users_per_year"], year=2025)
        assert y2025 == {
            "year": 2025,
            "nbusers": 1,
            "lab_users": 1,
            "other_users": 0,
            "a8": 0,
            "m3": 1,
            "nrf52dk": 0,
        }
        assert summary["users_per_year"][0]["year"] == 2012

    def test_usage_split_across_months(self, summary):
        usage = summary["usage_per_month"]
        january = pick(usage, month="2026-01", archi="a8")
        february = pick(usage, month="2026-02", archi="a8")
        assert january["node_hours"] == 1.0
        assert february["node_hours"] == 1.0
        assert february["usage_rate"] == round(100 * 1 / (1 * 28 * 24), 3)
        assert january["peak_nodes"] == 1

    def test_last_month_ends_with_the_data(self, summary):
        march = pick(summary["usage_per_month"], month="2026-03", archi="m3")
        # 0.5 node hour (stopped at the end of the data: 0) over 14.5 days
        assert march["node_hours"] == 0.0
        assert march["usage_rate"] == 0

    def test_no_fleet_no_rate(self, summary):
        assert all(
            i["usage_rate"] == 0
            for i in summary["usage_per_month"]
            if i["archi"] == "nrf52dk"
        )

    def test_nodes_per_exp(self, summary):
        m3 = {
            i["bucket"]: i["nbexps"]
            for i in summary["nodes_per_exp"]
            if i["period"] == "total" and i["archi"] == "m3"
        }
        assert m3["1"] == 1 and m3["2-5"] == 1 and sum(m3.values()) == 2

    def test_hourly_usage_paris_time(self, summary):
        hourly = summary["hourly_usage"]
        # 23:00-01:00 UTC on Jan 31 (winter): 00:00-02:00 in Paris
        a8 = {i["hour"]: i["usage_rate"] for i in hourly if i["archi"] == "a8"}
        assert a8[0] > 0 and a8[1] > 0
        assert a8[23] == 0
        assert len(hourly) == 24 * 4

    def test_users_by_country(self, summary):
        countries = summary["users_by_country"]
        france = pick(countries, country="France")
        assert (france["registered"], france["active_last_year"]) == (2, 1)
        assert pick(countries, country="United States of America")["registered"] == 1
        # unknown countries are summed in "other"
        assert pick(countries, country="other")["registered"] == 1
        europe = pick(summary["users_by_continent"], continent="Europe")
        assert europe["registered"] == 2


class TestPeak:
    def test_peak_carried_into_a_month_without_event(self):
        # 3 nodes from Jan 31 for 30 days: nothing starts or stops in February
        exp = Experiment(
            start=datetime(2026, 1, 31),
            duration=30 * 24 * 60,
            user="u",
            lab=False,
            nb_nodes={ALL_NODES: 3, "m3": 3},
        )
        last = Experiment(
            start=datetime(2026, 3, 31),
            duration=1,
            user="u",
            lab=False,
            nb_nodes={ALL_NODES: 1, "m3": 1},
        )
        summary = UsageSummary([exp, last], [], {ALL_NODES: 10, "m3": 10})
        february = pick(summary.usage_per_month(), month="2026-02", archi="m3")
        assert february["peak_nodes"] == 3
        assert february["usage_rate"] == 30.0


class TestBuildSummaryFile:
    def test_writes_the_file(self, stats_dir):
        path = Path(build_summary_file(str(stats_dir), NODES))
        assert path.name == "usage-summary.json"
        assert json.loads(path.read_text())["version"] == 1
        assert not [p for p in stats_dir.iterdir() if p.name.startswith(".")]

    def test_failure_keeps_the_previous_file(self, stats_dir):
        previous = stats_dir / "usage-summary.json"
        previous.write_text('{"version": 0}')
        (stats_dir / "users.json").write_text("not json")
        with pytest.raises(json.JSONDecodeError):
            build_summary_file(str(stats_dir), NODES)
        assert previous.read_text() == '{"version": 0}'
