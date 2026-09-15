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
