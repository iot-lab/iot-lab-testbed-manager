import base64
from enum import StrEnum
from pathlib import Path


class FirmwareFormat(StrEnum):
    ELF = "ELF"
    HEX = "HEX"
    BIN = "BIN"
    UNKNOWN = "UNKNOWN"


_ELF_MAGIC = b"\x7fELF"


def detect_format(path: Path) -> FirmwareFormat:
    try:
        data = path.read_bytes()
        if data[:4] == _ELF_MAGIC:
            return FirmwareFormat.ELF
        if data[:1] == b":":
            return FirmwareFormat.HEX
        if data:
            return FirmwareFormat.BIN
        return FirmwareFormat.UNKNOWN
    except OSError:
        return FirmwareFormat.UNKNOWN


def decode_base64_if_needed(path: Path) -> None:
    """Decode firmware file if it was base64-encoded (web portal upload)."""
    try:
        content = path.read_bytes()
        if content[:4] == _ELF_MAGIC or content[:1] == b":":
            return
        decoded = base64.b64decode(content)
        path.write_bytes(decoded)
    except Exception:
        pass
