# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for StatisticsService."""

from unittest.mock import MagicMock

import pytest


@pytest.fixture
def tmp_settings(tmp_path):
    s = MagicMock()
    s.experiments_home_path = str(tmp_path)
    s.experiments_profiles_path = "profiles"
    s.firmwares_path = "firmwares"
    return s


class TestStatisticsService:
    def test_save_and_get(self, tmp_settings):
        from app.services.statistics_service import StatisticsService

        svc = StatisticsService(tmp_settings)
        svc.save_statistics("users", [{"login": "alice"}])
        result = svc.get_statistics("users")
        assert result == [{"login": "alice"}]

    def test_file_exists(self, tmp_settings):
        from app.services.statistics_service import StatisticsService

        svc = StatisticsService(tmp_settings)
        assert not svc.statistics_file_exists("users")
        svc.save_statistics("users", [])
        assert svc.statistics_file_exists("users")

    def test_get_statistics_date(self, tmp_settings):
        from datetime import datetime

        from app.services.statistics_service import StatisticsService

        svc = StatisticsService(tmp_settings)
        svc.save_statistics("test", {"x": 1})
        dt = svc.get_statistics_date("test")
        assert isinstance(dt, datetime)

    def test_get_missing_raises(self, tmp_settings):
        from app.services.statistics_service import StatisticsService

        svc = StatisticsService(tmp_settings)
        with pytest.raises(FileNotFoundError):
            svc.get_statistics("missing")

    def test_get_date_missing_raises(self, tmp_settings):
        from app.services.statistics_service import StatisticsService

        svc = StatisticsService(tmp_settings)
        with pytest.raises(FileNotFoundError):
            svc.get_statistics_date("missing")


class TestUpdateStatisticsFiles:
    async def test_pages_with_nodes_are_saved(self, tmp_settings):
        """The nodes of a job are a set: the pages are dumped in JSON mode."""
        from unittest.mock import AsyncMock

        from app.routers.statistics import _do_update_statistics
        from app.schemas.oar import JobDetails
        from app.services.statistics_service import StatisticsService

        stats = StatisticsService(tmp_settings)
        users = MagicMock()
        users.get_users.return_value = []
        experiments = AsyncMock()
        experiments.get_experiments_total.return_value = {"terminated": 1}
        experiments.get_experiments.return_value = [
            JobDetails(id=7, nb_nodes=1, nodes={"m3-1.lille.iot-lab.info"})
        ]

        await _do_update_statistics(stats, users, experiments)

        page = stats.get_statistics("experiments-0")
        assert page == [{"id": 7, "nb_nodes": 1, "nodes": ["m3-1.lille.iot-lab.info"]}]


class TestStatisticsPath:
    def test_path_and_missing(self, tmp_settings):
        from app.services.statistics_service import StatisticsService

        svc = StatisticsService(tmp_settings)
        svc.save_statistics("usage-summary", {"version": 1})
        assert svc.statistics_path("usage-summary").name == "usage-summary.json"
        assert svc.statistics_dir().name == "statistics_new_api"
        with pytest.raises(FileNotFoundError):
            svc.statistics_path("missing")
