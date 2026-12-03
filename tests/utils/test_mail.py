# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for mail utility functions: send_email and send_template_email."""

import aiosmtplib
import pytest

SMTP_KWARGS = dict(
    smtp_host="localhost",
    smtp_port=25,
    admin_email="admin@iot-lab.info",
    subject="Test subject",
    to_address="user@iot-lab.info",
)


@pytest.fixture()
def mock_aiosmtplib_send(monkeypatch):
    """Replace aiosmtplib.send with an async no-op; returns a call-recorder list."""
    calls = []

    async def _fake_send(msg, **kwargs):
        calls.append({"msg": msg, **kwargs})
        # aiosmtplib.send returns (errors, response line)
        return {}, "250 2.0.0 Ok: queued as 4TEST"

    monkeypatch.setattr("app.utils.mail.aiosmtplib.send", _fake_send)
    return calls


@pytest.fixture()
def mock_aiosmtplib_send_raises(monkeypatch):
    """Replace aiosmtplib.send with an async stub that raises SMTPException."""

    async def _fake_send(msg, **kwargs):
        raise aiosmtplib.SMTPException("connection refused")

    monkeypatch.setattr("app.utils.mail.aiosmtplib.send", _fake_send)


class TestMailTemplates:
    def test_render_activation_template(self):
        from app.schemas.user import User
        from app.utils.mail import _render

        user = User(
            login="alice",
            firstName="Alice",
            lastName="Smith",
            email="alice@example.com",
            status="active",
        )
        user.sha256hash = "a" * 64
        body = _render(
            "registration-user-email-validation.vm",
            {"user": user, "apiurl": "http://iot-lab.info"},
        )
        assert "Alice" in body
        assert "Smith" in body
        assert "a" * 64 in body
        assert "http://iot-lab.info" in body

    def test_render_admin_subscription(self):
        from app.schemas.user import User
        from app.utils.mail import _render

        user = User(
            login="alice",
            firstName="Alice",
            lastName="Smith",
            email="alice@example.com",
            organization="INRIA",
            city="Grenoble",
            country="France",
            category="Academic",
            motivations="Research",
        )
        body = _render(
            "registration-admin-subscription.vm",
            {"user": user, "apiurl": "http://iot-lab.info"},
        )
        assert "Alice" in body
        assert "INRIA" in body
        assert "Academic" in body

    def test_render_reset_password(self):
        from app.schemas.user import User
        from app.utils.mail import _render

        user = User(login="alice", firstName="Alice", lastName="Smith")
        user.password = "Secret1!"
        body = _render(
            "reset-user-password.vm", {"user": user, "apiurl": "http://iot-lab.info"}
        )
        assert "alice" in body
        assert "Secret1!" in body

    def test_render_missing_template_fallback(self):
        from app.utils.mail import _render

        body = _render("nonexistent.vm", {"key": "value"})
        assert "value" in body

    def test_render_admin_activation(self):
        from app.schemas.user import User
        from app.utils.mail import _render

        user = User(login="alice", firstName="Alice", lastName="Smith")
        body = _render(
            "registration-admin-activation.vm",
            {"user": user, "apiurl": "http://iot-lab.info"},
        )
        assert "alice" in body
        assert "Alice" in body


class TestSendEmail:
    async def test_sends_message(self, mock_aiosmtplib_send):
        from app.utils.mail import send_email

        await send_email(**SMTP_KWARGS, body="Hello")
        assert len(mock_aiosmtplib_send) == 1

    async def test_passes_hostname_and_port(self, mock_aiosmtplib_send):
        from app.utils.mail import send_email

        await send_email(**SMTP_KWARGS, body="Hello")
        call = mock_aiosmtplib_send[0]
        assert call["hostname"] == "localhost"
        assert call["port"] == 25

    async def test_message_headers(self, mock_aiosmtplib_send):
        from app.utils.mail import send_email

        await send_email(**SMTP_KWARGS, body="Hello")
        msg = mock_aiosmtplib_send[0]["msg"]
        assert msg["Subject"] == "Test subject"
        assert msg["From"] == "admin@iot-lab.info"
        assert msg["To"] == "user@iot-lab.info"

    async def test_message_body(self, mock_aiosmtplib_send):
        from app.utils.mail import send_email

        await send_email(**SMTP_KWARGS, body="Hello world")
        msg = mock_aiosmtplib_send[0]["msg"]
        assert "Hello world" in msg.get_payload(decode=True).decode()

    async def test_smtp_error_is_reraised(self, mock_aiosmtplib_send_raises):
        from app.utils.mail import send_email

        with pytest.raises(aiosmtplib.SMTPException, match="connection refused"):
            await send_email(**SMTP_KWARGS, body="Hello")

    async def test_smtp_error_is_logged(self, mock_aiosmtplib_send_raises, caplog):
        import logging

        from app.utils.mail import send_email

        with caplog.at_level(logging.ERROR, logger="app.utils.mail"):
            with pytest.raises(aiosmtplib.SMTPException):
                await send_email(**SMTP_KWARGS, body="Hello")

        assert any("user@iot-lab.info" in r.message for r in caplog.records)


class TestSendTemplateEmail:
    async def test_renders_and_sends(self, mock_aiosmtplib_send):
        from app.utils.mail import send_template_email

        await send_template_email(
            **SMTP_KWARGS,
            template_name="nonexistent.vm",
            context={"key": "rendered-value"},
        )
        assert len(mock_aiosmtplib_send) == 1
        body = mock_aiosmtplib_send[0]["msg"].get_payload(decode=True).decode()
        assert "rendered-value" in body

    async def test_smtp_error_propagates(self, mock_aiosmtplib_send_raises):
        from app.utils.mail import send_template_email

        with pytest.raises(aiosmtplib.SMTPException):
            await send_template_email(
                **SMTP_KWARGS,
                template_name="nonexistent.vm",
                context={},
            )


class TestSendEmailLogsRelayResponse:
    @pytest.mark.anyio
    async def test_queue_id_logged(self, mock_aiosmtplib_send, caplog):
        import logging

        from app.utils.mail import send_email

        with caplog.at_level(logging.INFO, logger="app.utils.mail"):
            await send_email("smtp", 25, "admin@x", "subj", "body", "to@x")
        assert "queued as 4TEST" in caplog.text
        assert "to@x" in caplog.text
