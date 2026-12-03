# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for ProfilesService."""

from unittest.mock import MagicMock

import pytest


@pytest.fixture
def tmp_settings(tmp_path):
    s = MagicMock()
    s.experiments_home_path = str(tmp_path)
    s.experiments_profiles_path = "profiles"
    s.firmwares_path = "firmwares"
    return s


class TestProfilesService:
    @staticmethod
    def _m3_profile(name: str):
        from app.schemas.profile import M3Consumption, M3Profile

        return M3Profile(
            profilename=name,
            nodearch="m3",
            consumption=M3Consumption(
                current=True, voltage=True, power=True, period=8244, average=1
            ),
        )

    @staticmethod
    def _a8_profile(name: str):
        from app.schemas.profile import A8Profile, M3Consumption

        return A8Profile(
            profilename=name,
            nodearch="a8",
            consumption=M3Consumption(
                current=True, voltage=True, power=True, period=8244, average=1
            ),
        )

    def test_save_and_get_profile(self, tmp_settings):
        from app.services.profiles_service import ProfilesService

        svc = ProfilesService(tmp_settings)
        svc.save_profile(self._m3_profile("myprofile"), "alice")
        retrieved = svc.get_profile("myprofile", "alice")
        assert retrieved.profilename == "myprofile"

    def test_get_profiles_empty(self, tmp_settings):
        from app.services.profiles_service import ProfilesService

        svc = ProfilesService(tmp_settings)
        assert svc.get_profiles("alice") == []

    def test_duplicate_profile_raises(self, tmp_settings):
        from app.services.profiles_service import ProfilesService

        svc = ProfilesService(tmp_settings)
        p = self._m3_profile("myprofile")
        svc.save_profile(p, "alice")
        with pytest.raises(ValueError, match="already exist"):
            svc.save_profile(p, "alice")

    def test_delete_profile(self, tmp_settings):
        from app.services.profiles_service import ProfilesService

        svc = ProfilesService(tmp_settings)
        svc.save_profile(self._m3_profile("myprofile"), "alice")
        svc.delete_profile("myprofile", "alice")
        with pytest.raises(FileNotFoundError):
            svc.get_profile("myprofile", "alice")

    def test_delete_missing_raises(self, tmp_settings):
        from app.services.profiles_service import ProfilesService

        svc = ProfilesService(tmp_settings)
        with pytest.raises(FileNotFoundError):
            svc.delete_profile("missing", "alice")

    def test_modify_profile_rename(self, tmp_settings):
        from app.services.profiles_service import ProfilesService

        svc = ProfilesService(tmp_settings)
        svc.save_profile(self._m3_profile("old"), "alice")
        svc.modify_profile(self._m3_profile("new"), "alice", "old")
        svc.get_profile("new", "alice")
        with pytest.raises(FileNotFoundError):
            svc.get_profile("old", "alice")

    def test_get_profiles_filter_by_archi(self, tmp_settings):
        from app.services.profiles_service import ProfilesService

        svc = ProfilesService(tmp_settings)
        svc.save_profile(self._m3_profile("m3p"), "alice")
        svc.save_profile(self._a8_profile("a8p"), "alice")
        m3_only = svc.get_profiles("alice", archi="m3")
        assert len(m3_only) == 1
        assert m3_only[0].profilename == "m3p"

    def test_get_profiles_skips_invalid_json(self, tmp_settings):
        from pathlib import Path

        from app.services.profiles_service import ProfilesService

        svc = ProfilesService(tmp_settings)
        # Write a valid profile so the dir exists
        svc.save_profile(self._m3_profile("valid"), "alice")
        # Inject a corrupt JSON file
        profile_dir = (
            Path(tmp_settings.experiments_home_path)
            / "alice"
            / tmp_settings.experiments_profiles_path
        )
        (profile_dir / "corrupt.json").write_text("not-valid-json")
        result = svc.get_profiles("alice")
        # Only the valid one is returned
        assert all(p.profilename != "corrupt" for p in result)

    def test_modify_profile_rename_conflict_raises(self, tmp_settings):
        from app.services.profiles_service import ProfilesService

        svc = ProfilesService(tmp_settings)
        svc.save_profile(self._m3_profile("p1"), "alice")
        svc.save_profile(self._m3_profile("p2"), "alice")
        with pytest.raises(ValueError, match="already exist"):
            svc.modify_profile(self._m3_profile("p2"), "alice", "p1")

    def test_get_profiles_skips_non_file_entries(self, tmp_settings):
        """Line 52: subdirectory inside profile dir is skipped."""
        from pathlib import Path

        from app.services.profiles_service import ProfilesService

        svc = ProfilesService(tmp_settings)
        profile_dir = (
            Path(tmp_settings.experiments_home_path)
            / "alice"
            / tmp_settings.experiments_profiles_path
        )
        profile_dir.mkdir(parents=True, exist_ok=True)
        (profile_dir / "subdir").mkdir()
        result = svc.get_profiles("alice")
        assert result == []
