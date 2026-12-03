# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Statistics cache — filesystem-backed JSON files."""

import json
import logging
from datetime import datetime
from pathlib import Path

from app.core.config import Settings

logger = logging.getLogger(__name__)


def _stats_dir(settings: Settings) -> Path:
    d = Path(settings.experiments_home_path) / "statistics_new_api"
    d.mkdir(parents=True, exist_ok=True)
    return d


class StatisticsService:
    def __init__(self, settings: Settings):
        self._settings = settings

    def _stats_dir(self) -> Path:
        return _stats_dir(self._settings)

    def statistics_dir(self) -> Path:
        """Directory of the cached statistics (created if missing)."""
        return self._stats_dir()

    def statistics_path(self, stat_name: str) -> Path:
        """Path of a cached statistics file, FileNotFoundError if missing."""
        f = self._stats_dir() / f"{stat_name}.json"
        if not f.is_file():
            raise FileNotFoundError(f"Statistics file {stat_name} doesn't exist")
        return f

    def statistics_file_exists(self, stat_name: str) -> bool:
        return (self._stats_dir() / f"{stat_name}.json").is_file()

    def get_statistics_date(self, stat_name: str) -> datetime:
        f = self._stats_dir() / f"{stat_name}.json"
        if not f.is_file():
            raise FileNotFoundError(f"Statistics file {stat_name} doesn't exist")
        return datetime.fromtimestamp(f.stat().st_mtime)

    def get_statistics(self, stat_name: str) -> list:
        f = self._stats_dir() / f"{stat_name}.json"
        if not f.is_file():
            raise FileNotFoundError(f"Statistics file {stat_name} doesn't exist")
        return json.loads(f.read_text())

    def save_statistics(self, stat_name: str, data: object) -> None:
        f = self._stats_dir() / f"{stat_name}.json"
        f.write_text(json.dumps(data))
