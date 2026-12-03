# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Profile CRUD — filesystem-backed per-user profiles."""

import json
import logging
from pathlib import Path

from pydantic import TypeAdapter

from app.core.config import Settings
from app.schemas.profile import (
    Profile,
)

_ProfileAdapter: TypeAdapter = TypeAdapter(Profile)  # type: ignore[type-arg]

logger = logging.getLogger(__name__)


def _profile_dir(settings: Settings, user_login: str) -> Path:
    d = (
        Path(settings.experiments_home_path)
        / user_login
        / settings.experiments_profiles_path
    )
    d.mkdir(parents=True, exist_ok=True)
    return d


def _read_profile(profile_dir: Path, profile_name: str) -> Profile:
    f = profile_dir / f"{profile_name}.json"
    if not f.is_file():
        raise FileNotFoundError(f"{f} doesn't exist")
    data = json.loads(f.read_text())
    return _ProfileAdapter.validate_python(data)


class ProfilesService:
    def __init__(self, settings: Settings):
        self._settings = settings

    def _profile_dir(self, user_login: str) -> Path:
        return _profile_dir(self._settings, user_login)

    def check_destinations(self, profile: Profile, user_login: str) -> None:
        """:raises ValueError: a streaming destination of the profile is not
        a destination of the user"""
        from app.services.destinations_service import DestinationsService

        if profile.streaming is None:
            return
        DestinationsService(self._settings).check_profile_destinations(
            profile.streaming.get_external_destinations(), user_login
        )

    def get_profile(self, profile_name: str, user_login: str) -> Profile:
        return _read_profile(self._profile_dir(user_login), profile_name)

    def get_profiles(self, user_login: str, archi: str = "all") -> list[Profile]:
        profiles = []
        profile_dir = self._profile_dir(user_login)
        for f in profile_dir.iterdir():
            if not f.is_file() or f.suffix != ".json":
                continue
            try:
                data = json.loads(f.read_text())
                nodearch = data.get("nodearch", "")
                if archi != "all" and archi != nodearch:
                    continue
                profile = _ProfileAdapter.validate_python(data)
                profiles.append(profile)
            except Exception as exc:  # noqa: BLE001 - list the valid ones
                logger.warning("Skipping invalid profile file %s: %s", f, exc)
        return sorted(profiles, key=lambda p: (p.profilename or "").lower())

    def save_profile(self, profile: Profile, user_login: str) -> Profile:
        profile_dir = self._profile_dir(user_login)
        existing = self.get_profiles(user_login, "all")
        for existing_p in existing:
            if existing_p.profilename == profile.profilename:
                raise ValueError(f"Profile {profile.profilename} already exist")
        profile.validate_fields()
        self.check_destinations(profile, user_login)
        (profile_dir / f"{profile.profilename}.json").write_text(
            profile.model_dump_json(exclude_none=True)
        )
        return profile

    def modify_profile(
        self, profile: Profile, user_login: str, old_profile_name: str
    ) -> None:
        profile.validate_fields()
        self.check_destinations(profile, user_login)
        if old_profile_name != profile.profilename:
            existing = self.get_profiles(user_login, "all")
            for existing_p in existing:
                if existing_p.profilename == profile.profilename:
                    raise ValueError(f"Profile {profile.profilename} already exist")
        profile_dir = self._profile_dir(user_login)
        (profile_dir / f"{profile.profilename}.json").write_text(
            profile.model_dump_json(exclude_none=True)
        )
        if old_profile_name != profile.profilename:
            (profile_dir / f"{old_profile_name}.json").unlink(missing_ok=True)

    def delete_profile(self, profile_name: str, user_login: str) -> None:
        profile_dir = self._profile_dir(user_login)
        f = profile_dir / f"{profile_name}.json"
        if not f.is_file():
            raise FileNotFoundError(f"{f} doesn't exist")
        f.unlink()
