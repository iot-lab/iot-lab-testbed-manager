# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Radio links between the nodes: measures uploaded by the campaigns, and
what the API answers about them."""

import re
from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator

SITE_PATTERN = r"^[a-z0-9-]+$"
MEASURE_ID_PATTERN = r"^\d{8}T\d{6}Z$"
NODE_PATTERN = re.compile(r"^[a-z0-9-]+-\d+$")
DATE_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
ID_FORMAT = "%Y%m%dT%H%M%SZ"


class Radio(StrEnum):
    """Radio technologies measured."""

    ieee802154 = "ieee802154"
    ble = "ble"


class MeasureState(StrEnum):
    """What the testbed manager does with a measure.

    Only the published ones are served; a draft failed a check and waits
    for an admin to publish or reject it.
    """

    draft = "draft"
    published = "published"
    rejected = "rejected"


class NodeStatus(StrEnum):
    """What happened to a node of a campaign."""

    measured = "measured"
    not_alive = "not_alive"
    deploy_failed = "deploy_failed"
    boot_failed = "boot_failed"
    no_answer = "no_answer"


def parse_date(value: str) -> datetime:
    """Date of a measure file, in UTC.

    >>> parse_date("2026-12-04T22:00:12Z").isoformat()
    '2026-12-04T22:00:12+00:00'
    """
    return datetime.strptime(value, DATE_FORMAT).replace(tzinfo=UTC)


def measure_id(start: str) -> str:
    """Id of a measure, from its start date.

    >>> measure_id("2026-12-04T22:00:12Z")
    '20261204T220012Z'
    """
    return parse_date(start).strftime(ID_FORMAT)


class Configuration(BaseModel):
    """Settings of a round of a measure."""

    channel: int
    power: int


class MeasureDescription(BaseModel):
    """The measure.json file of a measure."""

    model_config = ConfigDict(extra="allow")

    site: str = Field(pattern=SITE_PATTERN)
    radio: Radio
    start: str
    stop: str
    channels: list[int] = Field(min_length=1)
    powers: list[int] = Field(min_length=1)
    default: Configuration
    frame_size: int = Field(gt=0)
    frames: int = Field(gt=0)
    candidates: int = Field(ge=0)
    measured: int = Field(ge=0)
    complete: bool
    experiment: int | None = None

    @field_validator("start", "stop")
    @classmethod
    def _check_date(cls, value: str) -> str:
        parse_date(value)
        return value


class Check(BaseModel):
    """A check of an uploaded measure."""

    name: str
    ok: bool
    detail: str


class MeasureInfo(BaseModel):
    """A measure kept by the testbed manager."""

    id: str
    state: MeasureState
    start: str
    stop: str
    channels: list[int]
    powers: list[int]
    candidates: int
    measured: int
    complete: bool
    links: int
    checks: list[Check]


class MeasureList(BaseModel):
    items: list[MeasureInfo]


class MeasureNode(BaseModel):
    """A node of a measure, a line of nodes.csv."""

    node: str
    archi: str
    x: str
    y: str
    z: str
    status: NodeStatus


class MeasureDetails(BaseModel):
    """A measure: its measure.json, its state and its nodes."""

    id: str
    state: MeasureState
    checks: list[Check]
    measure: dict
    nodes: list[MeasureNode]


class MeasureStateUpdate(BaseModel):
    state: MeasureState


class RadioSummary(BaseModel):
    """What is known of a radio on a site: the current view."""

    site: str
    radio: Radio
    measure: str
    date: str
    oldest: str
    channels: list[int]
    powers: list[int]
    default: Configuration
    candidates: int
    measured: int
    links: int


class RadioSummaryList(BaseModel):
    items: list[RadioSummary]


class LinkNode(BaseModel):
    """A node of an answer about links.

    ``measured`` is the date of its measure in the configuration, None when
    it has none: its missing links are then unknown, not absent.
    """

    node: str
    network_address: str
    x: str
    y: str
    z: str
    measured: str | None


class Link(BaseModel):
    """A direction of a pair of nodes in a configuration."""

    tx: str
    rx: str
    sent: int
    received: int
    prr: float
    rssi: float
    rssi_std: float
    rssi_min: int
    rssi_max: int
    lqi: float | None
    measure: str


class Links(BaseModel):
    site: str
    radio: Radio
    configuration: Configuration
    nodes: list[LinkNode]
    items: list[Link]
    truncated: bool


class Neighbors(BaseModel):
    """How many nodes a node hears and is heard by, above a threshold."""

    node: str
    network_address: str
    measured: str | None
    hears: int
    heard_by: int


class NeighborsList(BaseModel):
    site: str
    radio: Radio
    configuration: Configuration
    items: list[Neighbors]
