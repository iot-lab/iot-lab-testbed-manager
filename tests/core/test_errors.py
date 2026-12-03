# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for the Java-compatible error body."""

from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from app.core.deps import get_firmware_service
from app.core.security import get_current_user
from app.main import app
from app.schemas.user import User


def _client() -> TestClient:
    app.dependency_overrides[get_current_user] = lambda: User(login="alice")
    return TestClient(app)


class TestErrorBody:
    def teardown_method(self):
        app.dependency_overrides.clear()

    def test_http_exception_has_code_and_message(self):
        svc = MagicMock()
        svc.get_firmware.side_effect = FileNotFoundError("Firmware x doesn't exist")
        app.dependency_overrides[get_firmware_service] = lambda: svc
        r = _client().get("/firmwares/x")
        assert r.status_code == 404
        body = r.json()
        assert body["code"] == 404
        assert body["message"] == "Firmware x doesn't exist"
        assert body["detail"] == "Firmware x doesn't exist"

    def test_unauthenticated_keeps_www_authenticate_header(self):
        app.dependency_overrides.clear()
        r = TestClient(app).get("/user")
        assert r.status_code == 401
        assert r.headers.get("www-authenticate") == "Basic"
        assert r.json()["message"]

    def test_validation_error_is_json_with_message(self):
        r = _client().get("/experiments/not-an-int")
        assert r.status_code == 422
        body = r.json()
        assert body["code"] == 422
        assert isinstance(body["message"], str)
        assert isinstance(body["detail"], list)


class TestEmptyPassword:
    def test_empty_basic_auth_password_is_401(self):
        """ldap3 refuses simple binds without a password; that must surface as
        an authentication failure, not a 500."""
        app.dependency_overrides.clear()
        r = TestClient(app).get("/user", auth=("alice", ""))
        assert r.status_code == 401


class TestErrorDetail:
    def test_message_used_when_present(self):
        from app.core.errors import error_detail

        assert error_detail(ValueError("bad nodes")) == "bad nodes"

    def test_type_used_when_the_exception_has_no_message(self):
        """httpx timeouts carry no message: without the fallback the API
        answers 500 with an empty detail and the log says nothing."""
        import httpx

        from app.core.errors import error_detail

        assert error_detail(httpx.ReadTimeout("")) == "ReadTimeout"


class TestErrorLogging:
    def teardown_method(self):
        app.dependency_overrides.clear()

    def test_server_error_logs_the_wrapped_cause_traceback(self, caplog):
        import logging

        svc = MagicMock()
        try:
            raise ConnectionError("oar unreachable")
        except ConnectionError as cause:
            wrapped = RuntimeError("Get firmware error")
            wrapped.__cause__ = cause
        svc.get_firmware.side_effect = wrapped
        app.dependency_overrides[get_firmware_service] = lambda: svc
        with caplog.at_level(logging.ERROR, logger="app.core.errors"):
            r = _client().get("/firmwares/x")
        assert r.status_code == 500
        assert "GET /firmwares/x -> 500 Get firmware error" in caplog.text
        assert "ConnectionError: oar unreachable" in caplog.text

    def test_client_error_is_logged_at_info(self, caplog):
        import logging

        svc = MagicMock()
        svc.get_firmware.side_effect = FileNotFoundError("Firmware x doesn't exist")
        app.dependency_overrides[get_firmware_service] = lambda: svc
        with caplog.at_level(logging.INFO, logger="app.core.errors"):
            _client().get("/firmwares/x")
        records = [r for r in caplog.records if r.name == "app.core.errors"]
        assert records[0].levelno == logging.INFO
        assert "404 Firmware x doesn't exist" in records[0].getMessage()

    def test_unauthenticated_is_not_logged(self, caplog):
        import logging

        with caplog.at_level(logging.INFO, logger="app.core.errors"):
            TestClient(app).get("/user")
        assert not [r for r in caplog.records if r.name == "app.core.errors"]

    def test_validation_error_logs_location_not_input(self, caplog):
        import logging

        with caplog.at_level(logging.INFO, logger="app.core.errors"):
            _client().get("/experiments/not-an-int")
        records = [r for r in caplog.records if r.name == "app.core.errors"]
        problems = records[0].getMessage().split("->", 1)[1]
        assert "path.id" in problems
        assert "not-an-int" not in problems
