# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Destinations of the streamed measures of each user

One JSON file per user (settings.streaming_destinations_file in the user
directory of experiments_home_path), secrets encrypted with
settings.streaming_secret_key (Fernet). The secrets are never returned to
the user, only to the streaming proxy (admin).
"""

import json
import logging
import os
import tempfile
from pathlib import Path
from urllib.parse import quote

import httpx
from cryptography.fernet import Fernet, InvalidToken

from app.clients.rest_client import RestClient, RestClientError
from app.core.config import Settings
from app.schemas.streaming import (
    StreamingDestination,
    StreamingDestinationAccess,
    StreamingDestinationInfo,
)
from app.services.profiles_service import ProfilesService

logger = logging.getLogger(__name__)


class StreamingProxyError(Exception):
    """The streaming proxy is not set, can't be reached or refused the call

    unavailable: not set or not reachable (503), else an unexpected answer
    """

    def __init__(self, message: str, *, unavailable: bool) -> None:
        super().__init__(message)
        self.unavailable = unavailable


class DestinationsService:
    def __init__(self, settings: Settings):
        self._settings = settings
        self._profiles = ProfilesService(settings)

    def _file(self, user_login: str) -> Path:
        return (
            Path(self._settings.experiments_home_path)
            / user_login
            / self._settings.streaming_destinations_file
        )

    def _fernet(self) -> Fernet:
        if not self._settings.streaming_secret_key:
            raise ValueError(
                "Destinations with a secret are not available on this testbed"
            )
        return Fernet(self._settings.streaming_secret_key.encode())

    def _read(self, user_login: str) -> dict[str, dict]:
        """Stored destinations by name: name, url, auth, secret (encrypted)"""
        f = self._file(user_login)
        if not f.is_file():
            return {}
        return {d["name"]: d for d in json.loads(f.read_text())}

    def _write(self, user_login: str, destinations: dict[str, dict]) -> None:
        f = self._file(user_login)
        f.parent.mkdir(parents=True, exist_ok=True)
        # written to a private file, then renamed: never a partial file
        fd, tmp = tempfile.mkstemp(dir=f.parent, prefix=f".{f.name}.")
        try:
            with os.fdopen(fd, "w") as out:
                json.dump(sorted(destinations.values(), key=lambda d: d["name"]), out)
            os.replace(tmp, f)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def get_names(self, user_login: str) -> set[str]:
        return set(self._read(user_login))

    def get_destinations(self, user_login: str) -> list[StreamingDestinationInfo]:
        return [
            StreamingDestinationInfo(
                name=d["name"],
                url=d["url"],
                auth=d["auth"],
                secret_set=d.get("secret") is not None,
            )
            for d in self._read(user_login).values()
        ]

    def get_destinations_access(
        self, user_login: str
    ) -> list[StreamingDestinationAccess]:
        """The destinations with their secrets (streaming proxy). A secret that
        can't be decrypted (key changed) is left out and logged."""
        result = []
        for d in self._read(user_login).values():
            secret = None
            if d.get("secret") is not None:
                try:
                    secret = self._fernet().decrypt(d["secret"].encode()).decode()
                except (InvalidToken, ValueError):
                    logger.error(
                        "Secret of the destination %s of %s can't be decrypted",
                        d["name"],
                        user_login,
                    )
                    continue
            result.append(
                StreamingDestinationAccess(
                    name=d["name"], url=d["url"], auth=d["auth"], secret=secret
                )
            )
        return result

    def save_destination(
        self, destination: StreamingDestination, user_login: str
    ) -> None:
        destination.validate_fields()
        destinations = self._read(user_login)
        if destination.name in destinations:
            raise ValueError(f"Destination {destination.name} already exist")
        if destination.auth != "none" and destination.secret is None:
            raise ValueError("You must set the secret of the authentication")
        destinations[destination.name] = self._stored(destination, None)
        self._write(user_login, destinations)

    def modify_destination(
        self, destination: StreamingDestination, user_login: str, name: str
    ) -> None:
        """Replace destination `name`; its secret is kept when `destination`
        has none and the authentication is the same"""
        if destination.name != name:
            raise ValueError("A destination can't be renamed")
        destination.validate_fields()
        destinations = self._read(user_login)
        if name not in destinations:
            raise FileNotFoundError(f"Destination {name} doesn't exist")
        previous = destinations[name]
        kept_secret = None
        if destination.secret is None and destination.auth == previous["auth"]:
            kept_secret = previous.get("secret")
        if (
            destination.auth != "none"
            and destination.secret is None
            and not kept_secret
        ):
            raise ValueError("You must set the secret of the authentication")
        destinations[name] = self._stored(destination, kept_secret)
        self._write(user_login, destinations)

    def delete_destination(self, name: str, user_login: str) -> None:
        """:raises ValueError: the destination is used by profiles"""
        destinations = self._read(user_login)
        if name not in destinations:
            raise FileNotFoundError(f"Destination {name} doesn't exist")
        users = sorted(
            profile.profilename or ""
            for profile in self._profiles.get_profiles(user_login)
            if profile.streaming and name in (profile.streaming.destinations or [])
        )
        if users:
            raise ValueError(
                f"Destination {name} is used by the profiles: {', '.join(users)}"
            )
        del destinations[name]
        self._write(user_login, destinations)

    async def test_destination(self, name: str, user_login: str) -> dict:
        """Send one test point to a destination of the user, through the
        streaming proxy admin API: its answer {"ok": bool, "error": str|None}

        :raises FileNotFoundError: unknown destination
        :raises StreamingProxyError: proxy not set, unreachable or refusing
        """
        if name not in self.get_names(user_login):
            raise FileNotFoundError(f"Destination {name} doesn't exist")
        if not self._settings.streaming_admin_url:
            raise StreamingProxyError(
                "Streaming is not available on this testbed", unavailable=True
            )
        try:
            answer = await RestClient(self._settings.streaming_admin_url).post(
                f"users/{quote(user_login, safe='')}/destinations/{name}/test",
                "",
                headers={
                    "Authorization": f"Bearer {self._settings.streaming_admin_token}"
                },
            )
        except RestClientError as exc:
            if exc.status_code == 404:
                raise FileNotFoundError(f"Destination {name} doesn't exist") from exc
            logger.error("Destination test of %s refused: %s", user_login, exc)
            raise StreamingProxyError(
                "Destination test refused by the streaming proxy", unavailable=False
            ) from exc
        except httpx.HTTPError as exc:
            logger.error("Streaming proxy unavailable: %s", exc)
            raise StreamingProxyError(
                "Streaming proxy unavailable", unavailable=True
            ) from exc
        try:
            result = json.loads(answer)
        except ValueError:
            result = None
        if not isinstance(result, dict):
            logger.error("Destination test of %s: unexpected proxy answer", user_login)
            raise StreamingProxyError(
                "Unexpected answer of the streaming proxy", unavailable=False
            )
        return {"ok": bool(result.get("ok")), "error": result.get("error")}

    def check_profile_destinations(self, names: list[str], user_login: str) -> None:
        """:raises ValueError: a destination of a profile doesn't exist"""
        if not names:
            return
        missing = sorted(set(names) - self.get_names(user_login))
        if missing:
            raise ValueError(f"Streaming destination {missing[0]} doesn't exist")

    def _stored(
        self, destination: StreamingDestination, encrypted_secret: str | None
    ) -> dict:
        secret = encrypted_secret
        if destination.secret is not None:
            secret = self._fernet().encrypt(destination.secret.encode()).decode()
        return {
            "name": destination.name,
            "url": destination.url,
            "auth": destination.auth,
            "secret": secret,
        }
