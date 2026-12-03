# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Multipart parsing sized for firmware uploads."""

from fastapi import Request
from starlette.datastructures import FormData

from app.core.config import get_settings


def form_part_limit() -> int:
    """Largest multipart part accepted, in bytes.

    Starlette caps non-file form fields at 1 MiB by default. The webportal
    sends firmwares as data-URL string fields (base64: 4/3 of the size plus a
    header), so allow 1.5 times the firmware limit; the decoded size is checked
    afterwards against FIRMWARE_MAX_SIZE_MB by the services.
    """
    return int(get_settings().firmware_max_size_mb * 1.5 * 1024 * 1024)


async def read_form(request: Request) -> FormData:
    return await request.form(max_part_size=form_part_limit())
