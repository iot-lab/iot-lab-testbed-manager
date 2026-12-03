# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for firmware utility functions: detect_format and decode_base64_if_needed."""

import hashlib

import pytest

from app.utils.firmware import (
    FirmwareFormat,
    check_firmware_size,
    decode_base64_bytes,
    decode_base64_if_needed,
    detect_format,
    detect_format_bytes,
    firmware_md5_name,
)


class TestFirmwareMd5Name:
    def test_prefixes_with_md5(self):
        content = b"\x7fELF" + b"\x00" * 8
        md5 = hashlib.md5(content).hexdigest()
        assert firmware_md5_name("fw.elf", content) == f"{md5}_fw.elf"

    def test_already_prefixed_unchanged(self):
        content = b"\x7fELF" + b"\x00" * 8
        md5 = hashlib.md5(content).hexdigest()
        name = f"{md5}_fw.elf"
        assert firmware_md5_name(name, content) == name


class TestDetectFormatBytes:
    def test_elf(self):
        assert detect_format_bytes(b"\x7fELF" + b"\x00" * 8) == FirmwareFormat.ELF

    def test_hex(self):
        assert detect_format_bytes(b":1000\n") == FirmwareFormat.HEX

    def test_bin(self):
        assert detect_format_bytes(b"\x00\x01\x02\x03") == FirmwareFormat.BIN

    def test_empty_is_unknown(self):
        assert detect_format_bytes(b"") == FirmwareFormat.UNKNOWN


class TestDecodeBase64Bytes:
    def test_elf_returned_unchanged(self):
        content = b"\x7fELF" + b"\x00" * 8
        assert decode_base64_bytes(content) is content

    def test_data_url_decoded(self):
        """The webportal uploads FileReader.readAsDataURL output."""
        import base64

        original = b"\x7fELF" + b"\x00" * 8
        data_url = b"data:application/octet-stream;base64," + base64.b64encode(original)
        assert decode_base64_bytes(data_url) == original

    def test_data_url_without_mime_decoded(self):
        import base64

        original = b"\x00\x01\x02"
        data_url = b"data:;base64," + base64.b64encode(original)
        assert decode_base64_bytes(data_url) == original

    def test_bare_base64_returned_unchanged(self):
        """Not a data URL: a raw firmware that happens to look like base64."""
        import base64

        content = base64.b64encode(b"\x7fELF" + b"\x00" * 8)
        assert decode_base64_bytes(content) is content

    def test_raw_binary_returned_unchanged(self):
        raw = bytes(range(256)) * 4
        assert decode_base64_bytes(raw) is raw

    def test_invalid_data_url_payload_returned_unchanged(self):
        bad = b"data:;base64,not!!valid==base64@@"
        assert decode_base64_bytes(bad) is bad


class TestDetectFormat:
    def test_elf(self, tmp_path):
        f = tmp_path / "fw.elf"
        f.write_bytes(b"\x7fELF" + b"\x00" * 100)
        assert detect_format(f) == FirmwareFormat.ELF

    def test_hex(self, tmp_path):
        f = tmp_path / "fw.hex"
        f.write_bytes(b":10000000112233445566778899AABBCCDDEEFF0000\n")
        assert detect_format(f) == FirmwareFormat.HEX

    def test_bin(self, tmp_path):
        f = tmp_path / "fw.bin"
        f.write_bytes(b"\x00\x01\x02\x03" * 100)
        assert detect_format(f) == FirmwareFormat.BIN

    def test_unknown_empty(self, tmp_path):
        f = tmp_path / "fw.unknown"
        f.write_bytes(b"")
        assert detect_format(f) == FirmwareFormat.UNKNOWN

    def test_nonexistent_file_returns_unknown(self, tmp_path):
        assert detect_format(tmp_path / "missing.bin") == FirmwareFormat.UNKNOWN

    def test_unreadable_file_returns_unknown(self, tmp_path):
        f = tmp_path / "fw.bin"
        f.write_bytes(b"\x00" * 4)
        f.chmod(0o000)
        try:
            assert detect_format(f) == FirmwareFormat.UNKNOWN
        finally:
            f.chmod(0o644)


class TestDecodeBase64:
    def test_not_base64_unchanged(self, tmp_path):
        content = b"\x7fELF" + b"\x00" * 20
        f = tmp_path / "fw.elf"
        f.write_bytes(content)
        decode_base64_if_needed(f)
        assert f.read_bytes() == content

    def test_base64_decoded(self, tmp_path):
        import base64

        original = b"\x7fELF" + b"\x00" * 20
        encoded = b"data:application/octet-stream;base64," + base64.b64encode(original)
        f = tmp_path / "fw.b64"
        f.write_bytes(encoded)
        decode_base64_if_needed(f)
        assert f.read_bytes() == original

    def test_nonexistent_file_is_silent(self, tmp_path):
        decode_base64_if_needed(tmp_path / "missing.bin")

    def test_invalid_base64_leaves_file_unchanged(self, tmp_path):
        bad = b"not!!valid==base64@@"
        f = tmp_path / "fw.bad"
        f.write_bytes(bad)
        decode_base64_if_needed(f)
        assert f.read_bytes() == bad

    def test_hex_file_not_rewritten(self, tmp_path):
        content = b":10000000AABBCCDDEEFF\n"
        f = tmp_path / "fw.hex"
        f.write_bytes(content)
        decode_base64_if_needed(f)
        assert f.read_bytes() == content


class TestCheckFirmwareSize:
    def test_empty_rejected(self):
        with pytest.raises(ValueError, match="empty"):
            check_firmware_size(b"", 16)

    def test_at_limit_accepted(self):
        check_firmware_size(b"\x00" * (2 * 1024 * 1024), 2)

    def test_above_limit_rejected(self):
        with pytest.raises(ValueError, match="limit of 2 MB"):
            check_firmware_size(b"\x00" * (2 * 1024 * 1024 + 1), 2)
