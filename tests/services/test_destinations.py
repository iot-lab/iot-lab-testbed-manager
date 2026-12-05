# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for DestinationsService."""

import json
import stat
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from cryptography.fernet import Fernet

from app.schemas.profile import M3Profile, ProfileEvents, ProfileStreaming
from app.schemas.streaming import StreamingDestination
from app.services.destinations_service import DestinationsService
from app.services.profiles_service import ProfilesService

_URL = "https://influx.example.org/api/v2/write?org=lab&bucket=iotlab"


@pytest.fixture
def settings(tmp_path):
    s = MagicMock()
    s.experiments_home_path = str(tmp_path)
    s.experiments_profiles_path = "profiles"
    s.streaming_destinations_file = ".streaming-destinations.json"
    s.streaming_secret_key = Fernet.generate_key().decode()
    return s


@pytest.fixture
def svc(settings):
    return DestinationsService(settings)


def _destination(name="mylab", auth="token", secret="s3cret"):
    return StreamingDestination(name=name, url=_URL, auth=auth, secret=secret)


def _streaming_profile(name, destinations):
    return M3Profile(
        profilename=name,
        outputs=["streaming"],
        streaming=ProfileStreaming(period=10, destinations=destinations),
        events=ProfileEvents(gpios=["gpio1"]),
    )


def test_save_and_list(svc, settings):
    svc.save_destination(_destination(), "alice")
    svc.save_destination(_destination("open", auth="none", secret=None), "alice")
    infos = svc.get_destinations("alice")
    assert [(d.name, d.auth, d.secret_set) for d in infos] == [
        ("mylab", "token", True),
        ("open", "none", False),
    ]
    # encrypted at rest, private file
    f = Path(settings.experiments_home_path) / "alice" / ".streaming-destinations.json"
    assert "s3cret" not in f.read_text()
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    stored = {d["name"]: d for d in json.loads(f.read_text())}
    assert stored["open"]["secret"] is None
    # the proxy gets the secret
    access = {d.name: d for d in svc.get_destinations_access("alice")}
    assert access["mylab"].secret == "s3cret"
    assert access["open"].secret is None
    assert svc.get_destinations("bob") == []


def test_save_errors(svc, settings):
    svc.save_destination(_destination(), "alice")
    with pytest.raises(ValueError, match="already exist"):
        svc.save_destination(_destination(), "alice")
    with pytest.raises(ValueError, match="secret of the authentication"):
        svc.save_destination(_destination("other", secret=None), "alice")
    with pytest.raises(ValueError, match="reserved"):
        svc.save_destination(_destination("iotlab"), "alice")
    settings.streaming_secret_key = ""
    with pytest.raises(ValueError, match="not available on this testbed"):
        svc.save_destination(_destination("nokey"), "alice")
    # no secret: no key needed
    svc.save_destination(_destination("open", auth="none", secret=None), "alice")


def test_modify(svc):
    svc.save_destination(_destination(), "alice")
    # no secret, same authentication: secret kept
    changed = StreamingDestination(
        name="mylab", url="https://vm.example.org/influx/write", auth="token"
    )
    svc.modify_destination(changed, "alice", "mylab")
    (access,) = svc.get_destinations_access("alice")
    assert (access.url, access.secret) == (
        "https://vm.example.org/influx/write",
        "s3cret",
    )
    # another authentication needs its secret
    with pytest.raises(ValueError, match="secret of the authentication"):
        svc.modify_destination(
            _destination(auth="bearer", secret=None), "alice", "mylab"
        )
    svc.modify_destination(_destination(auth="bearer", secret="new"), "alice", "mylab")
    (access,) = svc.get_destinations_access("alice")
    assert (access.auth, access.secret) == ("bearer", "new")
    with pytest.raises(ValueError, match="can't be renamed"):
        svc.modify_destination(_destination("other"), "alice", "mylab")
    with pytest.raises(FileNotFoundError):
        svc.modify_destination(_destination("other"), "alice", "other")


def test_delete_refused_while_used(svc, settings):
    svc.save_destination(_destination(), "alice")
    profiles = ProfilesService(settings)
    profiles.save_profile(_streaming_profile("p1", ["iotlab", "mylab"]), "alice")
    with pytest.raises(ValueError, match="used by the profiles: p1"):
        svc.delete_destination("mylab", "alice")
    profiles.delete_profile("p1", "alice")
    svc.delete_destination("mylab", "alice")
    assert svc.get_destinations("alice") == []
    with pytest.raises(FileNotFoundError):
        svc.delete_destination("mylab", "alice")


def test_profile_destinations_checked(svc, settings):
    profiles = ProfilesService(settings)
    with pytest.raises(ValueError, match="destination mylab doesn't exist"):
        profiles.save_profile(_streaming_profile("p1", ["mylab"]), "alice")
    svc.save_destination(_destination(), "alice")
    profiles.save_profile(_streaming_profile("p1", ["mylab"]), "alice")
    with pytest.raises(ValueError, match="destination other doesn't exist"):
        profiles.modify_profile(_streaming_profile("p1", ["other"]), "alice", "p1")


def test_secret_not_decrypted(svc, settings):
    svc.save_destination(_destination(), "alice")
    svc.save_destination(_destination("open", auth="none", secret=None), "alice")
    # key changed: the destination is left out
    settings.streaming_secret_key = Fernet.generate_key().decode()
    assert [d.name for d in svc.get_destinations_access("alice")] == ["open"]


# --- destination test through the streaming proxy ---------------------------


@pytest.mark.anyio
async def test_destination_test(svc, settings):
    from unittest.mock import AsyncMock, patch

    settings.streaming_admin_url = "https://streaming-proxy/admin"
    settings.streaming_admin_token = "admin-token"
    svc.save_destination(_destination(), "alice")
    with patch("app.services.destinations_service.RestClient") as rest_class:
        rest_class.return_value.post = AsyncMock(
            return_value='{"ok": false, "error": "HTTP 401: bad token"}'
        )
        result = await svc.test_destination("mylab", "alice")
    assert result == {"ok": False, "error": "HTTP 401: bad token"}
    rest_class.assert_called_once_with("https://streaming-proxy/admin")
    rest_class.return_value.post.assert_awaited_once_with(
        "users/alice/destinations/mylab/test",
        "",
        headers={"Authorization": "Bearer admin-token"},
    )


@pytest.mark.anyio
async def test_destination_test_errors(svc, settings):
    from unittest.mock import AsyncMock, patch

    import httpx

    from app.clients.rest_client import RestClientError
    from app.services.destinations_service import StreamingProxyError

    settings.streaming_admin_url = "https://streaming-proxy/admin"
    settings.streaming_admin_token = "admin-token"
    svc.save_destination(_destination(), "alice")
    with patch("app.services.destinations_service.RestClient") as rest_class:
        rest_class.return_value.post = AsyncMock()
        # unknown destination (and an invalid name): no call
        for name in ("other", ".."):
            with pytest.raises(FileNotFoundError):
                await svc.test_destination(name, "alice")
        rest_class.return_value.post.assert_not_awaited()

        rest_class.return_value.post.side_effect = RestClientError(
            "404", status_code=404
        )
        with pytest.raises(FileNotFoundError):
            await svc.test_destination("mylab", "alice")

        rest_class.return_value.post.side_effect = RestClientError(
            "403", status_code=403
        )
        with pytest.raises(StreamingProxyError) as info:
            await svc.test_destination("mylab", "alice")
        assert not info.value.unavailable

        rest_class.return_value.post.side_effect = httpx.ConnectError("down")
        with pytest.raises(StreamingProxyError) as info:
            await svc.test_destination("mylab", "alice")
        assert info.value.unavailable

    # streaming proxy not set
    settings.streaming_admin_url = ""
    with patch("app.services.destinations_service.RestClient") as rest_class:
        with pytest.raises(StreamingProxyError) as info:
            await svc.test_destination("mylab", "alice")
        assert info.value.unavailable
        rest_class.assert_not_called()


@pytest.mark.anyio
@pytest.mark.parametrize("answer", ["<html>bad gateway</html>", "[]", '"ok"', ""])
async def test_destination_test_unexpected_answer(svc, settings, answer):
    """Not a JSON object: an unexpected answer of the proxy (502)"""
    from unittest.mock import AsyncMock, patch

    from app.services.destinations_service import StreamingProxyError

    settings.streaming_admin_url = "https://streaming-proxy/admin"
    settings.streaming_admin_token = "admin-token"
    svc.save_destination(_destination(), "alice")
    with patch("app.services.destinations_service.RestClient") as rest_class:
        rest_class.return_value.post = AsyncMock(return_value=answer)
        with pytest.raises(StreamingProxyError) as info:
            await svc.test_destination("mylab", "alice")
    assert not info.value.unavailable


@pytest.mark.anyio
async def test_destination_test_quotes_the_login(svc, settings):
    from unittest.mock import AsyncMock, patch

    settings.streaming_admin_url = "https://streaming-proxy/admin"
    settings.streaming_admin_token = "admin-token"
    svc.save_destination(_destination(), "a?b#c")
    with patch("app.services.destinations_service.RestClient") as rest_class:
        rest_class.return_value.post = AsyncMock(return_value='{"ok": true}')
        await svc.test_destination("mylab", "a?b#c")
    path = rest_class.return_value.post.await_args.args[0]
    assert path == "users/a%3Fb%23c/destinations/mylab/test"
