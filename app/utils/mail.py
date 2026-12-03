# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

import logging
from email.mime.text import MIMEText
from pathlib import Path

import aiosmtplib
from jinja2 import Environment, FileSystemLoader, TemplateNotFound

logger = logging.getLogger(__name__)

_TEMPLATE_DIR = Path(__file__).parent.parent / "templates"


def _get_env() -> Environment:
    return Environment(
        loader=FileSystemLoader(str(_TEMPLATE_DIR)),
        autoescape=False,
        keep_trailing_newline=True,
    )


def _render(template_name: str, context: dict) -> str:
    """Render a template, trying .j2 then .vm suffix."""
    env = _get_env()
    base = template_name.removesuffix(".vm").removesuffix(".j2")
    for suffix in (".j2", ".vm"):
        try:
            return env.get_template(f"{base}{suffix}").render(**context)
        except TemplateNotFound:
            continue
    logger.warning("Template %s not found, using raw context", template_name)
    return str(context)


async def send_email(
    smtp_host: str,
    smtp_port: int,
    admin_email: str,
    subject: str,
    body: str,
    to_address: str,
) -> None:
    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"] = subject
    msg["From"] = admin_email
    msg["To"] = to_address
    try:
        _, response = await aiosmtplib.send(msg, hostname=smtp_host, port=smtp_port)
    except Exception as exc:
        logger.error("Failed to send email to %s: %s", to_address, exc)
        raise
    # The relay's acceptance line carries its queue id, needed to trace a
    # message that was accepted but never delivered.
    logger.info("Email sent to %s (%s): %s", to_address, subject, response)


async def send_template_email(
    smtp_host: str,
    smtp_port: int,
    admin_email: str,
    subject: str,
    template_name: str,
    context: dict,
    to_address: str,
) -> None:
    body = _render(template_name, context)
    await send_email(smtp_host, smtp_port, admin_email, subject, body, to_address)
