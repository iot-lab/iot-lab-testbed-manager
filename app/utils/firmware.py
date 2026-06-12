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


def firmware_md5_name(name: str, content: bytes) -> str:
    """Prefix a firmware name with the md5 of its content for dedup/versioning.

    Returns the name unchanged when it already starts with that md5 (matches the
    original Java ExperimentsValidator.getFirmwareName).
    """
    md5 = hashlib.md5(content).hexdigest()  # noqa: S324 - content addressing, not security
    if name.startswith(md5):
        return name
    return f"{md5}_{name}"


def decode_base64_bytes(content: bytes) -> bytes:
    """Return the decoded firmware bytes if base64-encoded, else unchanged."""
    if content[:4] == _ELF_MAGIC or content[:1] == b":":
        return content
    try:
        return base64.b64decode(content)
    except Exception:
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
