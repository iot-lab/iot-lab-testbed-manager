# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

import base64
import hashlib
from enum import StrEnum
from pathlib import Path


class FirmwareFormat(StrEnum):
    ELF = "ELF"
    HEX = "HEX"
    BIN = "BIN"
    UNKNOWN = "UNKNOWN"


_ELF_MAGIC = b"\x7fELF"


def detect_format_bytes(data: bytes) -> FirmwareFormat:
    """Detect a firmware format from its raw bytes (only the header is read)."""
    if data[:4] == _ELF_MAGIC:
        return FirmwareFormat.ELF
    if data[:1] == b":":
        return FirmwareFormat.HEX
    if data:
        return FirmwareFormat.BIN
    return FirmwareFormat.UNKNOWN


def detect_format(path: Path) -> FirmwareFormat:
    try:
        return detect_format_bytes(path.read_bytes())
    except OSError:
        return FirmwareFormat.UNKNOWN


def check_firmware_size(content: bytes, max_size_mb: int) -> None:
    """Refuse empty firmwares and firmwares larger than `max_size_mb` MiB."""
    if not content:
        raise ValueError("Firmware is empty")
    if len(content) > max_size_mb * 1024 * 1024:
        raise ValueError(f"Firmware size exceeds the limit of {max_size_mb} MB")


def firmware_md5_name(name: str, content: bytes) -> str:
    """Prefix a firmware name with the md5 of its content for dedup/versioning.

    Returns the name unchanged when it already starts with that md5 (matches the
    original Java ExperimentsValidator.getFirmwareName).
    """
    md5 = hashlib.md5(content).hexdigest()  # noqa: S324 - content addressing, not security
    if name.startswith(md5):
        return name
    return f"{md5}_{name}"


_DATA_URL_PREFIX = b"data:"


def decode_base64_bytes(content: bytes) -> bytes:
    """Decode a webportal upload, else return the bytes unchanged.

    The webportal reads files with FileReader.readAsDataURL and uploads the
    result verbatim: "data:<mime>;base64,<payload>". Only that shape is
    decoded (as the Java decodeBase64Firmware did); anything else, raw
    binaries included, is a firmware as-is. Decoding arbitrary content with
    the lenient base64 decoder would corrupt raw images.
    """
    if not content.startswith(_DATA_URL_PREFIX):
        return content
    header, sep, payload = content.partition(b",")
    if not sep or not header.endswith(b";base64"):
        return content
    try:
        return base64.b64decode(payload, validate=True)
    except (ValueError, TypeError):
        return content


def decode_base64_if_needed(path: Path) -> None:
    """Decode firmware file if it was base64-encoded (web portal upload)."""
    try:
        content = path.read_bytes()
    except OSError:
        return
    decoded = decode_base64_bytes(content)
    if decoded is not content:
        try:
            path.write_bytes(decoded)
        except OSError:
            pass
