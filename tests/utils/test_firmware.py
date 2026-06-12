"""Tests for firmware utility functions: detect_format and decode_base64_if_needed."""

from app.utils.firmware import FirmwareFormat, decode_base64_if_needed, detect_format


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
        encoded = base64.b64encode(original)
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
