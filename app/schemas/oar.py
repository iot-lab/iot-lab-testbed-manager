# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

from pydantic import BaseModel, ConfigDict, Field


class Resource(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    uid: str | None = None
    archi: str | None = None
    mobility_type: str | None = Field(None, alias="mobility_type")
    x: str | None = None
    y: str | None = None
    z: str | None = None
    mobile: int | None = None
    camera: int | None = None
    power_control: int | None = None
    power_consumption: int | None = None
    radio_sniffing: int | None = None
    gpio: int | None = None
    site: str | None = None
    network_address: str | None = None
    state: str | None = None


class JobDetails(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: int | None = None
    name: str | None = None
    user: str | None = None
    state: str | None = None
    nb_nodes: int | None = None
    effective_duration: int | None = None
    submitted_duration: int | None = None
    nodes: set[str] | None = None
    submission_date: str | None = None
    start_date: str | None = None
    stop_date: str | None = None
    scheduled_date: str | None = None


class JobsDetailsList(BaseModel):
    items: list[JobDetails]


class NodeState(BaseModel):
    network_address: str | None = None
    start_date: str | None = None
    stop_date: str | None = None
    state: str | None = None


class NodesStatesList(BaseModel):
    items: list[NodeState]
