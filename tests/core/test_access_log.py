# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for the access log middleware."""

import base64
import logging

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.core.access_log import USER_AGENT_MAX, AccessLogMiddleware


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
        assert line.endswith('ms alice basic "testclient"')
        assert "secret" not in line

    def test_anonymous_and_error_status(self, caplog):
        with caplog.at_level(logging.INFO, logger="app.access"):
            TestClient(_app()).get("/denied")
        line = _access_lines(caplog)[0]
        assert '"GET /denied" 403 ' in line
        assert line.endswith(' - none "testclient"')

    def test_unhandled_exception_is_logged_as_500(self, caplog):
        with caplog.at_level(logging.INFO, logger="app.access"):
            TestClient(_app(), raise_server_exceptions=False).get("/crash")
        assert '"GET /crash" 500 ' in _access_lines(caplog)[0]

    def test_malformed_authorization_is_anonymous(self, caplog):
        with caplog.at_level(logging.INFO, logger="app.access"):
            TestClient(_app()).get("/ok", headers={"Authorization": "Basic %%%"})
        # still counted as Basic: what the scheme field measures
        assert _access_lines(caplog)[0].endswith(' - basic "testclient"')

    def test_other_scheme_without_login_nor_credentials(self, caplog):
        with caplog.at_level(logging.INFO, logger="app.access"):
            TestClient(_app()).get("/ok", headers={"Authorization": "Bearer abc.def"})
        line = _access_lines(caplog)[0]
        assert line.endswith(' - bearer "testclient"')
        assert "abc.def" not in line

    def test_unexpected_scheme_name(self, caplog):
        with caplog.at_level(logging.INFO, logger="app.access"):
            TestClient(_app()).get("/ok", headers={"Authorization": "We!rd x"})
        assert _access_lines(caplog)[0].endswith(' - other "testclient"')

    def test_user_agent_escaped(self, caplog):
        """A User-Agent can't forge fields or lines of the log"""
        agent = 'curl/8.5 "x" \\ 200 1ms root'
        with caplog.at_level(logging.INFO, logger="app.access"):
            TestClient(_app()).get("/ok", headers={"User-Agent": agent})
        line = _access_lines(caplog)[0]
        assert line.endswith(' - none "curl/8.5 \\"x\\" \\\\ 200 1ms root"')

    def test_user_agent_cut(self, caplog):
        with caplog.at_level(logging.INFO, logger="app.access"):
            TestClient(_app()).get("/ok", headers={"User-Agent": "a" * 500})
        line = _access_lines(caplog)[0]
        assert line.endswith(' "' + "a" * USER_AGENT_MAX + '"')

    def test_no_user_agent(self, caplog):
        with caplog.at_level(logging.INFO, logger="app.access"):
            TestClient(_app()).get("/ok", headers={"User-Agent": ""})
        assert _access_lines(caplog)[0].endswith(" - none -")

    def test_login_escaped(self, caplog):
        """The login of a Basic header is the client's: escaped like the
        User-Agent, it can't break the fields of the line"""
        with caplog.at_level(logging.INFO, logger="app.access"):
            TestClient(_app()).get("/ok", headers=_basic("ali ce\n1"))
        assert "ms ali\\x20ce\\x0a1 basic " in _access_lines(caplog)[0]
