# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Usage summary of the testbed, for the statistics page of the web portal.

Built once a week from the statistics cache (the users and the pages of
terminated experiments written by the nightly statistics task) and the node
list, into one small JSON document of aggregates: no login, name or email.

The computations are ported from iot-lab-stats (periods_parser.py,
usage_parser.py, users_per_year.py, users_parser.py). This module only
imports the standard library: it runs in a child process (spawn), see
build_summary_file().
"""

import json
import os
import re
import statistics
import tempfile
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from app.services.country_continents import CONTINENTS, country_name

SUMMARY_VERSION = 1
SUMMARY_NAME = "usage-summary"

ALL_NODES = "all"
FIRST_YEAR = 2012
DATE_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
HOURLY_TIMEZONE = ZoneInfo("Europe/Paris")
TOP_COUNTRIES = 30
OTHER_COUNTRIES = "other"
UNKNOWN = "unknown"

# (name, months before the end of the data); None: no start limit
PERIODS: list[tuple[str, int | None]] = [
    ("total", None),
    ("last 5 years", 60),
    ("last year", 12),
    ("last 6 months", 6),
]

# (label, upper bound included); the last bucket is open-ended
NODES_BUCKETS: list[tuple[str, int | None]] = [
    ("1", 1),
    ("2-5", 5),
    ("6-10", 10),
    ("11-20", 20),
    ("21-50", 50),
    ("51-100", 100),
    ("101-200", 200),
    (">200", None),
]

# Names of the experiments of the RIOT lab exercises (MOOC, training
# notebooks): their users are counted apart in the users per year
LAB_EXPERIMENT_NAMES = re.compile(r"^(flash|hello[-_]world|riot-[a-z0-9-]+)$")

Month = tuple[int, int]


@dataclass(slots=True)
class Experiment:
    """What the summary needs of an experiment that started."""

    start: datetime  # UTC, naive
    duration: int  # minutes
    user: str
    lab: bool
    nb_nodes: dict[str, int]  # ALL_NODES and the archis of the fleet


# ---------------------------------------------------------------- helpers


def node_archi(hostname: str) -> str:
    """m3-12.grenoble.iot-lab.info -> m3"""
    return hostname.split(".")[0].rsplit("-", 1)[0]


def parse_date(value: str) -> datetime:
    return datetime.strptime(value, DATE_FORMAT)


def months_before(date: datetime, months: int) -> datetime:
    """Same day and time, `months` months earlier (day clipped to 28)."""
    index = date.year * 12 + date.month - 1 - months
    return date.replace(year=index // 12, month=index % 12 + 1, day=min(date.day, 28))


def month_of(date: datetime) -> Month:
    return (date.year, date.month)


def month_start(month: Month) -> datetime:
    return datetime(month[0], month[1], 1)


def next_month(month: Month) -> Month:
    year, mon = month
    return (year + 1, 1) if mon == 12 else (year, mon + 1)


def month_label(month: Month) -> str:
    return f"{month[0]:04d}-{month[1]:02d}"


def months_range(first: Month, last: Month) -> list[Month]:
    months = [first]
    while months[-1] < last:
        months.append(next_month(months[-1]))
    return months


def nodes_bucket(nb_nodes: int) -> str:
    for label, upper in NODES_BUCKETS:
        if upper is None or nb_nodes <= upper:
            return label
    raise ValueError(nb_nodes)


def is_lab_experiment(name: str | None) -> bool:
    return LAB_EXPERIMENT_NAMES.match((name or "").lower()) is not None


# ---------------------------------------------------------------- inputs


def fleet_sizes(nodes: Iterable[dict]) -> dict[str, int]:
    """Nodes not Dead per archi (m3:at86rf231 -> m3), and ALL_NODES.

    Only the archis of the node list are in the summary: the boards no
    longer in the testbed are left out (their experiments still count in
    ALL_NODES).
    """
    sizes: Counter[str] = Counter()
    for node in nodes:
        archi = (node.get("archi") or "").split(":")[0]
        if not archi:
            continue
        sizes.setdefault(archi, 0)
        if node.get("state") == "Dead":
            continue
        sizes[archi] += 1
        sizes[ALL_NODES] += 1
    sizes.setdefault(ALL_NODES, 0)
    return dict(sizes)


def experiment_of(item: dict, archis: set[str]) -> Experiment | None:
    """The Experiment of a cached job, None if it never started."""
    start_date = item.get("start_date")
    if not start_date:
        return None
    start = parse_date(start_date)
    if start.year < FIRST_YEAR:
        return None
    nb_nodes = {ALL_NODES: item.get("nb_nodes") or len(item.get("nodes") or [])}
    for hostname in item.get("nodes") or []:
        archi = node_archi(hostname)
        if archi in archis:
            nb_nodes[archi] = nb_nodes.get(archi, 0) + 1
    return Experiment(
        start=start,
        duration=item.get("effective_duration") or 0,
        user=item.get("user") or "",
        lab=is_lab_experiment(item.get("name")),
        nb_nodes=nb_nodes,
    )


def load_experiments(stats_dir: Path, archis: set[str]) -> list[Experiment]:
    """The experiments of the cached pages, read one page at a time.

    The pages can repeat experiments (paging of a moving list): each id is
    counted once, the first record kept.
    """
    offsets = json.loads((stats_dir / "experiments-offset.json").read_text())
    seen: set[int] = set()
    experiments = []
    for offset in offsets:
        page = stats_dir / f"experiments-{offset}.json"
        if not page.is_file():
            continue
        for item in json.loads(page.read_text()):
            exp_id = item.get("id")
            if exp_id in seen:
                continue
            seen.add(exp_id)
            exp = experiment_of(item, archis)
            if exp is not None:
                experiments.append(exp)
    return experiments


# ---------------------------------------------------------------- summary


class UsageSummary:
    """The figures of the summary, from the experiments, the users (login and
    country only are read) and the fleet."""

    def __init__(
        self,
        experiments: list[Experiment],
        users: Iterable[dict],
        fleet: dict[str, int],
        end: datetime | None = None,
    ) -> None:
        self.experiments = experiments
        self.users = [
            {"login": u.get("login"), "country": u.get("country")} for u in users
        ]
        self.fleet = fleet
        self.end = end or max((e.start for e in experiments), default=datetime.now())
        last_year = months_before(self.end, 12)
        recent = Counter(
            archi
            for e in experiments
            if e.start > last_year
            for archi in e.nb_nodes
            if archi != ALL_NODES
        )
        # most used boards of the last year first, then by name
        self.archis = sorted(
            (a for a in fleet if a != ALL_NODES), key=lambda a: (-recent[a], a)
        )
        self.series = [ALL_NODES] + self.archis

    # -------------------------------------------------- periods

    def period_start(self, months: int | None) -> datetime | None:
        return None if months is None else months_before(self.end, months)

    def selection(self, months: int | None, archi: str) -> list[tuple[Experiment, int]]:
        """(experiment, nodes of archi) of the experiments of the period
        using archi."""
        start = self.period_start(months)
        return [
            (e, e.nb_nodes[archi])
            for e in self.experiments
            if e.nb_nodes.get(archi, 0) > 0
            and (start is None or e.start > start)
            and e.start <= self.end
        ]

    def totals(self) -> list[dict]:
        items = []
        for period, months in PERIODS:
            for archi in self.series:
                selected = self.selection(months, archi)
                nodes = [nb for _, nb in selected]
                items.append(
                    {
                        "period": period,
                        "archi": archi,
                        "nbexps": len(selected),
                        "nbusers": len({e.user for e, _ in selected}),
                        "node_hours": round(
                            sum(e.duration * nb for e, nb in selected) / 60, 1
                        ),
                        "nodes_median": statistics.median(nodes) if nodes else 0,
                        "nodes_max": max(nodes, default=0),
                    }
                )
        return items

    def nodes_per_exp(self) -> list[dict]:
        items = []
        for period, months in PERIODS:
            for archi in self.series:
                counts = dict.fromkeys((label for label, _ in NODES_BUCKETS), 0)
                for _, nb in self.selection(months, archi):
                    counts[nodes_bucket(nb)] += 1
                items.extend(
                    {"period": period, "archi": archi, "bucket": b, "nbexps": n}
                    for b, n in counts.items()
                )
        return items

    # -------------------------------------------------- over time

    def months(self) -> list[Month]:
        first = min((e.start for e in self.experiments), default=self.end)
        # the month of the end is left out when the end is its first instant
        last = month_of(self.end - timedelta(microseconds=1))
        return months_range(month_of(first), last)

    def experiments_per_month(self) -> list[dict]:
        counts = Counter(month_of(e.start) for e in self.experiments)
        return [
            {"month": month_label(m), "nbexps": counts.get(m, 0)} for m in self.months()
        ]

    def users_per_year(self) -> list[dict]:
        users: dict[int, set[str]] = defaultdict(set)
        lab: dict[int, set[str]] = defaultdict(set)
        per_archi: dict[str, dict[int, set[str]]] = {
            a: defaultdict(set) for a in self.archis
        }
        for e in self.experiments:
            year = e.start.year
            users[year].add(e.user)
            if e.lab:
                lab[year].add(e.user)
            for archi in e.nb_nodes:
                if archi in per_archi:
                    per_archi[archi][year].add(e.user)
        items = []
        for year in range(FIRST_YEAR, self.end.year + 1):
            item = {
                "year": year,
                "nbusers": len(users[year]),
                "lab_users": len(lab[year]),
                "other_users": len(users[year] - lab[year]),
            }
            for archi in self.archis:
                item[archi] = len(per_archi[archi][year])
            items.append(item)
        return items

    def intervals(self, archi: str) -> list[tuple[datetime, datetime, int]]:
        """(start, stop, nodes of archi) of the experiments using archi,
        stopped at the end of the data."""
        intervals = []
        for e in self.experiments:
            nb = e.nb_nodes.get(archi, 0)
            if nb == 0 or e.duration <= 0 or e.start >= self.end:
                continue
            stop = min(e.start + timedelta(minutes=e.duration), self.end)
            intervals.append((e.start, stop, nb))
        return intervals

    def month_hours(self, month: Month) -> float:
        finish = min(month_start(next_month(month)), self.end)
        return (finish - month_start(month)).total_seconds() / 3600

    def usage_per_month(self) -> list[dict]:
        """Usage rate (node hours / (nodes x hours), percent) and peak of
        nodes in use at the same time, per month and archi."""
        months = self.months()
        index = {m: n for n, m in enumerate(months)}
        items = []
        for archi in self.series:
            intervals = self.intervals(archi)
            hours = [0.0] * len(months)
            for start, stop, nb in intervals:
                month = month_of(start)
                while month in index and month_start(month) < stop:
                    begin = max(start, month_start(month))
                    finish = min(stop, month_start(next_month(month)))
                    hours[index[month]] += nb * (finish - begin).total_seconds() / 3600
                    month = next_month(month)
            peaks = self._peaks(intervals, months)
            fleet = self.fleet.get(archi, 0)
            for n, month in enumerate(months):
                capacity = fleet * self.month_hours(month)
                items.append(
                    {
                        "month": month_label(month),
                        "archi": archi,
                        "node_hours": round(hours[n], 1),
                        "usage_rate": (
                            round(100 * hours[n] / capacity, 3) if capacity else 0
                        ),
                        "peak_nodes": peaks[n],
                    }
                )
        return items

    @staticmethod
    def _peaks(
        intervals: list[tuple[datetime, datetime, int]], months: list[Month]
    ) -> list[int]:
        """Highest number of nodes in use at the same time per month: sweep of
        the start (+nodes) and stop (-nodes) events, stops first at equal
        times; a month without event keeps the count running at its start."""
        events = []
        for start, stop, nb in intervals:
            events.append((start, 0, nb))
            events.append((stop, -1, -nb))
        events.sort(key=lambda event: (event[0], event[1]))
        peaks = [0] * len(months)
        index = {m: n for n, m in enumerate(months)}
        current = 0
        month_index = 0
        for date, _, delta in events:
            while (
                month_index + 1 < len(months)
                and month_start(months[month_index + 1]) <= date
            ):
                month_index += 1
                peaks[month_index] = max(peaks[month_index], current)
            current += delta
            n = index.get(month_of(date))
            if n is not None:
                peaks[n] = max(peaks[n], current)
        return peaks

    # -------------------------------------------------- moment of the day

    def hourly_usage(self) -> list[dict]:
        """Usage rate per hour of the day, Europe/Paris time, over the last
        12 months: node hours used in that hour of the day / (nodes x days
        x 1 hour), percent."""
        start = months_before(self.end, 12)
        days = (self.end - start).total_seconds() / 86400
        hours: dict[str, list[float]] = {a: [0.0] * 24 for a in self.series}
        for e in self.experiments:
            if e.start <= start or e.start > self.end or e.duration <= 0:
                continue
            current = e.start.replace(tzinfo=UTC)
            stop = min(e.start + timedelta(minutes=e.duration), self.end).replace(
                tzinfo=UTC
            )
            while current < stop:
                following = min(
                    stop,
                    current.replace(minute=0, second=0, microsecond=0)
                    + timedelta(hours=1),
                )
                hour = current.astimezone(HOURLY_TIMEZONE).hour
                fraction = (following - current).total_seconds() / 3600
                for archi, nb in e.nb_nodes.items():
                    if archi in hours:
                        hours[archi][hour] += nb * fraction
                current = following
        items = []
        for archi in self.series:
            capacity = self.fleet.get(archi, 0) * days
            for hour in range(24):
                items.append(
                    {
                        "hour": hour,
                        "archi": archi,
                        "usage_rate": (
                            round(100 * hours[archi][hour] / capacity, 3)
                            if capacity
                            else 0
                        ),
                    }
                )
        return items

    # -------------------------------------------------- users origin

    def users_by_country(self) -> tuple[list[dict], list[dict]]:
        """Registered users and users of the last year per country (the top
        TOP_COUNTRIES by registered users, the others summed) and per
        continent."""
        last_year = months_before(self.end, 12)
        active = {e.user for e in self.experiments if e.start > last_year}
        registered: Counter[str] = Counter()
        recent: Counter[str] = Counter()
        for user in self.users:
            country = country_name(user["country"]) or UNKNOWN
            registered[country] += 1
            if user["login"] in active:
                recent[country] += 1

        known = [c for c, _ in registered.most_common() if c != UNKNOWN]
        top = known[:TOP_COUNTRIES]
        countries = [
            {"country": c, "registered": registered[c], "active_last_year": recent[c]}
            for c in top
        ]
        others = [c for c in registered if c not in top]
        countries.append(
            {
                "country": OTHER_COUNTRIES,
                "registered": sum(registered[c] for c in others),
                "active_last_year": sum(recent[c] for c in others),
            }
        )

        continents: dict[str, dict[str, int]] = defaultdict(
            lambda: {"registered": 0, "active_last_year": 0}
        )
        for country, count in registered.items():
            continent = CONTINENTS.get(country, UNKNOWN)
            continents[continent]["registered"] += count
            continents[continent]["active_last_year"] += recent[country]
        by_continent = [
            {"continent": c, **v}
            for c, v in sorted(continents.items(), key=lambda kv: -kv[1]["registered"])
        ]
        return countries, by_continent

    # -------------------------------------------------- document

    def to_dict(self, generated: datetime | None = None) -> dict:
        countries, continents = self.users_by_country()
        generated = generated or datetime.now(UTC)
        return {
            "version": SUMMARY_VERSION,
            "generated": generated.strftime(DATE_FORMAT),
            "data_end": self.end.strftime(DATE_FORMAT),
            "archis": self.archis,
            "fleet": {a: self.fleet.get(a, 0) for a in self.series},
            "totals": self.totals(),
            "experiments_per_month": self.experiments_per_month(),
            "users_per_year": self.users_per_year(),
            "usage_per_month": self.usage_per_month(),
            "nodes_per_exp": self.nodes_per_exp(),
            "users_by_continent": continents,
            "users_by_country": countries,
            "hourly_usage": self.hourly_usage(),
        }


def build_summary(stats_dir: Path, nodes: list[dict]) -> dict:
    """The summary of the statistics cache of stats_dir and the node list."""
    fleet = fleet_sizes(nodes)
    archis = {a for a in fleet if a != ALL_NODES}
    experiments = load_experiments(stats_dir, archis)
    users = json.loads((stats_dir / "users.json").read_text())
    return UsageSummary(experiments, users, fleet).to_dict()


def write_json_atomic(path: Path, data: object) -> None:
    """Write data to path through a temporary file and a rename: a reader
    never gets a half written file, a failure keeps the previous one."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as fp:
            json.dump(data, fp, separators=(",", ":"))
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def build_summary_file(stats_dir: str, nodes: list[dict]) -> str:
    """Build the summary and write it next to the cache; returns its path.

    Entry point of the child process (picklable arguments only).
    """
    directory = Path(stats_dir)
    summary = build_summary(directory, nodes)
    path = directory / f"{SUMMARY_NAME}.json"
    write_json_atomic(path, summary)
    return str(path)
