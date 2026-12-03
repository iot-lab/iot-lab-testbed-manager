# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for OAR schemas.

JobDetails, Resource, JobsDetailsList, NodeState, NodesStatesList.
"""

from app.schemas.oar import (
    JobDetails,
    JobsDetailsList,
    NodesStatesList,
    NodeState,
    Resource,
)


class TestJobDetails:
    def test_basic(self):
        j = JobDetails(id=1, state="Running", user="alice")
        assert j.id == 1
        assert j.state == "Running"

    def test_serialization_excludes_none(self):
        j = JobDetails(id=42, state="Terminated", user="bob")
        data = j.model_dump(exclude_none=True)
        assert "nodes" not in data

    def test_with_nodes(self):
        j = JobDetails(
            id=42, state="Running", user="bob", nodes={"m3-1.grenoble.iot-lab.info"}
        )
        assert "m3-1.grenoble.iot-lab.info" in (j.nodes or set())


class TestResource:
    def test_basic(self):
        r = Resource(
            network_address="m3-1.grenoble.iot-lab.info",
            state="Alive",
            archi="m3:at86rf231",
            site="grenoble",
            uid="1",
        )
        assert r.site == "grenoble"
        assert r.uid == "1"


class TestJobsDetailsList:
    def test_empty(self):
        jdl = JobsDetailsList(items=[])
        assert jdl.items == []

    def test_with_jobs(self):
        jdl = JobsDetailsList(items=[JobDetails(id=1, state="Running")])
        assert jdl.items[0].id == 1


class TestNodeState:
    def test_fields(self):
        ns = NodeState(
            network_address="m3-1.grenoble.iot-lab.info",
            state="Alive",
            start_date="2026-01-01",
        )
        assert ns.network_address == "m3-1.grenoble.iot-lab.info"
        assert ns.state == "Alive"


class TestNodesStatesList:
    def test_empty(self):
        nsl = NodesStatesList(items=[])
        assert nsl.items == []

    def test_with_items(self):
        nsl = NodesStatesList(
            items=[
                NodeState(network_address="m3-1.grenoble.iot-lab.info", state="Alive")
            ]
        )
        assert len(nsl.items) == 1
