"""Tests for the access log middleware."""

import base64
import logging

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.core.access_log import AccessLogMiddleware


def _app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(AccessLogMiddleware)

    @app.get("/ok")
    def ok() -> dict:
        return {}

    @app.get("/denied")
    def denied() -> dict:
        raise HTTPException(403)

    @app.get("/crash")
    def crash() -> dict:
        raise RuntimeError("boom")

    return app


def _access_lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "app.access"]


def _basic(login: str) -> dict:
    token = base64.b64encode(f"{login}:secret".encode()).decode()
    return {"Authorization": f"Basic {token}"}


class TestAccessLog:
    def test_line_has_request_status_duration_and_login(self, caplog):
        with caplog.at_level(logging.INFO, logger="app.access"):
            TestClient(_app()).get("/ok?limit=5", headers=_basic("alice"))
        line = _access_lines(caplog)[0]
        assert '"GET /ok?limit=5" 200 ' in line
        assert line.endswith("ms alice")
        assert "secret" not in line

    def test_anonymous_and_error_status(self, caplog):
        with caplog.at_level(logging.INFO, logger="app.access"):
            TestClient(_app()).get("/denied")
        line = _access_lines(caplog)[0]
        assert '"GET /denied" 403 ' in line
        assert line.endswith(" -")

    def test_unhandled_exception_is_logged_as_500(self, caplog):
        with caplog.at_level(logging.INFO, logger="app.access"):
            TestClient(_app(), raise_server_exceptions=False).get("/crash")
        assert '"GET /crash" 500 ' in _access_lines(caplog)[0]

    def test_malformed_authorization_is_anonymous(self, caplog):
        with caplog.at_level(logging.INFO, logger="app.access"):
            TestClient(_app()).get("/ok", headers={"Authorization": "Basic %%%"})
        assert _access_lines(caplog)[0].endswith(" -")
