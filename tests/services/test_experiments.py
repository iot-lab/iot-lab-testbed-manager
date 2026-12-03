# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for ExperimentsService (read-only list/inventory queries)."""

from datetime import datetime
from unittest.mock import AsyncMock

import pytest

from app.services.experiments_service import ExperimentsService


@pytest.fixture
def oar():
    return AsyncMock()


@pytest.fixture
def svc(oar):
    return ExperimentsService(oar)


class TestGetRunningExperiments:
    async def test_delegates_to_oar(self, svc, oar):
        oar.get_jobs_details.return_value = []
        result = await svc.get_running_experiments("10", "0")
        oar.get_jobs_details.assert_awaited_once_with(
            "Running,Launching", "10", "0", include_nodes=True
        )
        assert result == []


class TestGetExperiments:
    async def test_delegates_to_oar(self, svc, oar):
        oar.get_jobs_details.return_value = []
        result = await svc.get_experiments("Terminated", "5", "0", include_nodes=False)
        oar.get_jobs_details.assert_awaited_once_with(
            "Terminated", "5", "0", include_nodes=False
        )
        assert result == []


class TestGetUserExperiments:
    async def test_delegates_to_oar(self, svc, oar):
        oar.get_jobs_details.return_value = []
        result = await svc.get_user_experiments("alice", "Running", "10", "0")
        oar.get_jobs_details.assert_awaited_once_with(
            "Running", "10", "0", include_nodes=False, user_login="alice"
        )
        assert result == []


class TestGetNodes:
    async def test_delegates_to_oar(self, svc, oar):
        oar.get_resources.return_value = []
        result = await svc.get_nodes("alice", "grenoble", "m3", "Alive")
        oar.get_resources.assert_awaited_once_with("alice", "grenoble", "m3", "Alive")
        assert result == []


class TestGetNodesId:
    async def test_returns_nodes_sites(self, svc, oar):
        from app.schemas.oar import Resource

        oar.get_resources.return_value = [
            Resource(
                network_address="m3-1.grenoble.iot-lab.info",
                archi="m3:at86rf231",
                state="Alive",
                site="grenoble",
            )
        ]
        result = await svc.get_nodes_id("alice", "all", "all", "all")
        assert any(s.site == "grenoble" for s in result.items)


class TestGetNodesDrawgantt:
    async def test_delegates_to_oar(self, svc, oar):
        oar.get_resources_states_db.return_value = []
        start = datetime(2024, 1, 1)
        stop = datetime(2024, 1, 2)
        result = await svc.get_nodes_drawgantt(start, stop)
        oar.get_resources_states_db.assert_awaited_once_with(start, stop)
        assert result == []


class TestGetExperimentsDrawgantt:
    async def test_delegates_to_oar(self, svc, oar):
        oar.get_jobs_details_db.return_value = []
        start = datetime(2024, 1, 1)
        stop = datetime(2024, 1, 2)
        result = await svc.get_experiments_drawgantt(start, stop)
        oar.get_jobs_details_db.assert_awaited_once_with(start, stop)
        assert result == []


class TestGetExperimentsTotal:
    async def test_delegates_to_oar(self, svc, oar):
        oar.get_jobs_total.return_value = {"terminated": 5}
        result = await svc.get_experiments_total()
        oar.get_jobs_total.assert_awaited_once_with()
        assert result == {"terminated": 5}

    async def test_per_user_delegates_to_oar(self, svc, oar):
        oar.get_jobs_total.return_value = {"terminated": 2}
        result = await svc.get_experiments_total_user("alice")
        oar.get_jobs_total.assert_awaited_once_with("alice")
        assert result == {"terminated": 2}


class TestGetSites:
    async def test_returns_site_names(self, svc, oar):
        oar.get_nodes_properties_by_na.return_value = {
            "m3-1.grenoble.iot-lab.info": {"site": "grenoble"},
            "m3-1.paris.iot-lab.info": {"site": "paris"},
        }
        result = await svc.get_sites()
        site_names = {s.site for s in result.items}
        assert "grenoble" in site_names
        assert "paris" in site_names

    async def test_missing_site_key_skipped(self, svc, oar):
        oar.get_nodes_properties_by_na.return_value = {
            "m3-1.grenoble.iot-lab.info": {"archi": "m3"},
        }
        result = await svc.get_sites()
        assert result.items == []


class TestGetSitesDetails:
    async def test_groups_nodes_by_site(self, svc, oar):
        oar.get_nodes_properties_by_na.return_value = {
            "m3-1.grenoble.iot-lab.info": {
                "network_address": "m3-1.grenoble.iot-lab.info",
                "site": "grenoble",
                "archi": "m3:at86rf231",
                "mobile": "0",
            },
            "m3-2.grenoble.iot-lab.info": {
                "network_address": "m3-2.grenoble.iot-lab.info",
                "site": "grenoble",
                "archi": "m3:at86rf231",
                "mobile": "1",
            },
            "a8-1.paris.iot-lab.info": {
                "network_address": "a8-1.paris.iot-lab.info",
                "site": "paris",
                "archi": "a8:at86rf231",
                "mobile": "0",
            },
        }
        result = await svc.get_sites_details()
        by_site = {s.site: s for s in result.items}
        assert set(by_site) == {"grenoble", "paris"}
        grenoble = by_site["grenoble"].archis or []
        assert len(grenoble) == 1
        assert grenoble[0].archi == "m3:at86rf231"
        assert grenoble[0].total == 2
        assert grenoble[0].mobile == 1
        paris = by_site["paris"].archis or []
        assert paris[0].total == 1

    async def test_missing_site_key_skipped(self, svc, oar):
        oar.get_nodes_properties_by_na.return_value = {
            "m3-1.grenoble.iot-lab.info": {"archi": "m3:at86rf231"},
        }
        result = await svc.get_sites_details()
        assert result.items == []
