# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for FirmwareService."""

from unittest.mock import MagicMock

import pytest


@pytest.fixture
def tmp_settings(tmp_path):
    s = MagicMock()
    s.experiments_home_path = str(tmp_path)
    s.experiments_profiles_path = "profiles"
    s.firmwares_path = "firmwares"
    s.firmware_max_size_mb = 16
    return s


class TestFirmwareService:
    def test_save_and_get_firmware(self, tmp_settings):
        from app.schemas.firmware import Firmware
        from app.services.firmware_service import FirmwareService

        svc = FirmwareService(tmp_settings)
        fw = Firmware(name="test", filename="test.elf", archi="m3")
        content = b"\x7fELF" + b"\x00" * 100
        saved = svc.save_user_firmware("alice", fw, content)
        assert saved.name == "test"

        retrieved = svc.get_firmware("alice", "test")
        assert retrieved.name == "test"

    def test_get_firmwares_empty(self, tmp_settings):
        from app.services.firmware_service import FirmwareService

        svc = FirmwareService(tmp_settings)
        result = svc.get_firmwares("alice")
        assert result == []

    def test_duplicate_firmware_raises(self, tmp_settings):
        from app.schemas.firmware import Firmware
        from app.services.firmware_service import FirmwareService

        svc = FirmwareService(tmp_settings)
        fw = Firmware(name="test", filename="test.elf", archi="m3")
        content = b"\x7fELF" + b"\x00" * 100
        svc.save_user_firmware("alice", fw, content)
        with pytest.raises(ValueError, match="already exists"):
            svc.save_user_firmware("alice", fw, content)

    def test_delete_firmware(self, tmp_settings):
        from app.schemas.firmware import Firmware
        from app.services.firmware_service import FirmwareService

        svc = FirmwareService(tmp_settings)
        fw = Firmware(name="test", filename="test.elf", archi="m3")
        svc.save_user_firmware("alice", fw, b"\x7fELF" + b"\x00" * 100)
        svc.delete_user_firmware("alice", "test")
        with pytest.raises(FileNotFoundError):
            svc.get_firmware("alice", "test")

    def test_delete_missing_raises(self, tmp_settings):
        from app.services.firmware_service import FirmwareService

        svc = FirmwareService(tmp_settings)
        with pytest.raises(FileNotFoundError):
            svc.delete_user_firmware("alice", "missing")

    def test_detect_format_elf(self, tmp_settings):
        from app.services.firmware_service import FirmwareService

        svc = FirmwareService(tmp_settings)
        assert svc.detect_format(b"\x7fELF" + b"\x00" * 50) == "elf"

    def test_detect_format_hex(self, tmp_settings):
        from app.services.firmware_service import FirmwareService

        svc = FirmwareService(tmp_settings)
        result = svc.detect_format(b":10000000112233445566778899AABBCCDDEEFF0000\n")
        assert result == "hex"

    def test_get_firmware_file(self, tmp_settings):
        from app.schemas.firmware import Firmware
        from app.services.firmware_service import FirmwareService

        svc = FirmwareService(tmp_settings)
        fw = Firmware(name="test", filename="test.elf", archi="m3")
        svc.save_user_firmware("alice", fw, b"\x7fELF" + b"\x00" * 100)
        path = svc.get_firmware_file("alice", "test")
        assert path.exists()
        assert path.name == "test.elf"

    def test_get_firmware_file_missing_raises(self, tmp_settings):
        from app.services.firmware_service import FirmwareService

        svc = FirmwareService(tmp_settings)
        with pytest.raises(FileNotFoundError):
            svc.get_firmware_file("alice", "missing")

    def test_get_firmware_file_missing_binary_raises(self, tmp_settings):
        """Line 42: meta exists but the actual file was deleted."""
        import json
        from pathlib import Path

        from app.services.firmware_service import FirmwareService

        svc = FirmwareService(tmp_settings)
        # Create meta without the actual file
        fw_dir = (
            Path(tmp_settings.experiments_home_path)
            / "alice"
            / tmp_settings.firmwares_path
            / "broken"
        )
        fw_dir.mkdir(parents=True, exist_ok=True)
        meta = {"name": "broken", "filename": "broken.elf", "archi": "m3"}
        (fw_dir / "broken.json").write_text(json.dumps(meta))
        # No broken.elf written
        with pytest.raises(FileNotFoundError):
            svc.get_firmware_file("alice", "broken")

    def test_get_firmwares_skips_non_dir_entries(self, tmp_settings):
        """Lines 106,109: non-directory entries in firmwares path are skipped."""
        from pathlib import Path

        from app.services.firmware_service import FirmwareService

        svc = FirmwareService(tmp_settings)
        # Create a stray file (not a directory) in the fw dir
        fw_dir = (
            Path(tmp_settings.experiments_home_path)
            / "alice"
            / tmp_settings.firmwares_path
        )
        fw_dir.mkdir(parents=True, exist_ok=True)
        (fw_dir / "stray.txt").write_text("ignore me")
        result = svc.get_firmwares("alice")
        assert result == []

    def test_get_firmwares_skips_dir_without_meta(self, tmp_settings):
        """Line 112: directory exists but no .json meta file inside."""
        from pathlib import Path

        from app.services.firmware_service import FirmwareService

        svc = FirmwareService(tmp_settings)
        fw_dir = (
            Path(tmp_settings.experiments_home_path)
            / "alice"
            / tmp_settings.firmwares_path
            / "nometa"
        )
        fw_dir.mkdir(parents=True, exist_ok=True)
        result = svc.get_firmwares("alice")
        assert result == []

    def test_get_firmwares_skips_invalid_meta(self, tmp_settings, caplog):
        """Malformed JSON meta is skipped, with a warning naming the file."""
        from pathlib import Path

        from app.services.firmware_service import FirmwareService

        svc = FirmwareService(tmp_settings)
        fw_dir = (
            Path(tmp_settings.experiments_home_path)
            / "alice"
            / tmp_settings.firmwares_path
            / "bad"
        )
        fw_dir.mkdir(parents=True, exist_ok=True)
        (fw_dir / "bad.json").write_text("not-valid-json")
        with caplog.at_level("WARNING", logger="app.services.firmware_service"):
            result = svc.get_firmwares("alice")
        assert result == []
        assert "Skipping invalid firmware meta" in caplog.text
        assert "bad.json" in caplog.text

    def test_get_firmwares_resource_type_filter(self, tmp_settings):
        """Line 119-120: resource_type filter excludes predefined.

        When only userdefined is requested.
        """
        from app.schemas.common import ResourceType
        from app.schemas.firmware import Firmware
        from app.services.firmware_service import FirmwareService

        svc = FirmwareService(tmp_settings)
        svc.save_predefined_firmware(
            Firmware(name="predef", filename="predef.elf", archi="m3"),
            b"\x7fELF" + b"\x00" * 50,
        )
        result = svc.get_firmwares("alice", resource_type=ResourceType.userdefined)
        assert all(fw.type == ResourceType.userdefined for fw in result)

    def test_get_firmwares_with_archi_filter(self, tmp_settings):
        from app.schemas.firmware import Firmware
        from app.services.firmware_service import FirmwareService

        svc = FirmwareService(tmp_settings)
        svc.save_user_firmware(
            "alice",
            Firmware(name="m3fw", filename="m3.elf", archi="m3"),
            b"\x7fELF" + b"\x00" * 50,
        )
        svc.save_user_firmware(
            "alice",
            Firmware(name="a8fw", filename="a8.elf", archi="a8"),
            b"\x7fELF" + b"\x00" * 50,
        )
        result = svc.get_firmwares("alice", archi="m3")
        assert all(fw.archi == "m3" for fw in result)
        assert len(result) == 1

    def test_save_predefined_firmware(self, tmp_settings):
        from app.schemas.firmware import Firmware
        from app.services.firmware_service import FirmwareService

        svc = FirmwareService(tmp_settings)
        fw = Firmware(name="predef", filename="predef.elf", archi="m3")
        saved = svc.save_predefined_firmware(fw, b"\x7fELF" + b"\x00" * 100)
        assert saved.name == "predef"
        retrieved = svc.get_firmware("alice", "predef")
        assert retrieved.name == "predef"

    def test_modify_firmware_rename(self, tmp_settings):
        from app.schemas.firmware import Firmware
        from app.services.firmware_service import FirmwareService

        svc = FirmwareService(tmp_settings)
        fw = Firmware(name="old", filename="old.elf", archi="m3")
        svc.save_user_firmware("alice", fw, b"\x7fELF" + b"\x00" * 50)
        new_fw = Firmware(name="new", filename="new.elf", archi="m3")
        svc.modify_user_firmware("alice", "old", new_fw, None)
        svc.get_firmware("alice", "new")
        with pytest.raises(FileNotFoundError):
            svc.get_firmware("alice", "old")

    def test_modify_firmware_rename_and_content(self, tmp_settings):
        """The web portal sends both at once when the user changes both."""
        from app.schemas.firmware import Firmware
        from app.services.firmware_service import FirmwareService

        svc = FirmwareService(tmp_settings)
        fw = Firmware(name="old", filename="old.elf", archi="m3")
        svc.save_user_firmware("alice", fw, b"\x7fELF" + b"\x00" * 50)
        content = b"\x7fELF" + b"\x01" * 64
        new_fw = Firmware(name="new", filename="new.elf", archi="m3")
        svc.modify_user_firmware("alice", "old", new_fw, content)
        assert [fw.name for fw in svc.get_firmwares("alice")] == ["new"]
        path = svc.get_firmware_file("alice", "new")
        assert path.read_bytes() == content
        assert sorted(f.name for f in path.parent.iterdir()) == ["new.elf", "new.json"]
        assert not (path.parent.parent / "old").exists()

    def test_modify_firmware_rename_keeps_the_file(self, tmp_settings):
        from app.schemas.firmware import Firmware
        from app.services.firmware_service import FirmwareService

        svc = FirmwareService(tmp_settings)
        content = b"\x7fELF" + b"\x00" * 50
        fw = Firmware(name="old", filename="fw.elf", archi="m3")
        svc.save_user_firmware("alice", fw, content)
        new_fw = Firmware(name="new", filename="fw.elf", archi="m3")
        svc.modify_user_firmware("alice", "old", new_fw, None)
        path = svc.get_firmware_file("alice", "new")
        assert path.read_bytes() == content
        assert sorted(f.name for f in path.parent.iterdir()) == ["fw.elf", "new.json"]

    def test_modify_firmware_rename_over_a_leftover(self, tmp_settings):
        """A directory without a description is not a firmware."""
        from app.schemas.firmware import Firmware
        from app.services.firmware_service import FirmwareService

        svc = FirmwareService(tmp_settings)
        content = b"\x7fELF" + b"\x00" * 50
        fw = Firmware(name="old", filename="fw.elf", archi="m3")
        svc.save_user_firmware("alice", fw, content)
        leftover = svc.get_firmware_file("alice", "old").parent.parent / "new"
        leftover.mkdir()
        (leftover / "old.json").write_text("{}")
        new_fw = Firmware(name="new", filename="fw.elf", archi="m3")
        svc.modify_user_firmware("alice", "old", new_fw, None)
        assert svc.get_firmware_file("alice", "new").read_bytes() == content

    def test_modify_firmware_old_one_kept_until_the_new_one_is_written(
        self, tmp_settings, monkeypatch
    ):
        from app.schemas.firmware import Firmware
        from app.services import firmware_service

        svc = firmware_service.FirmwareService(tmp_settings)
        fw = Firmware(name="old", filename="fw.elf", archi="m3")
        svc.save_user_firmware("alice", fw, b"\x7fELF" + b"\x00" * 50)

        def disk_full(*_args: object) -> None:
            raise OSError("No space left on device")

        monkeypatch.setattr(firmware_service, "_write_firmware", disk_full)
        new_fw = Firmware(name="new", filename="fw.elf", archi="m3")
        with pytest.raises(OSError, match="No space left"):
            svc.modify_user_firmware("alice", "old", new_fw, b"\x7fELF" + b"\x01" * 64)
        assert [fw.name for fw in svc.get_firmwares("alice")] == ["old"]
        assert svc.get_firmware_file("alice", "old").exists()

    def test_modify_firmware_update_content(self, tmp_settings):
        from app.schemas.firmware import Firmware
        from app.services.firmware_service import FirmwareService

        svc = FirmwareService(tmp_settings)
        fw = Firmware(name="fw1", filename="fw1.elf", archi="m3")
        svc.save_user_firmware("alice", fw, b"\x7fELF" + b"\x00" * 50)
        new_fw = Firmware(name="fw1", filename="fw1.elf", archi="m3")
        svc.modify_user_firmware("alice", "fw1", new_fw, b"\x7fELF" + b"\x00" * 64)
        path = svc.get_firmware_file("alice", "fw1")
        assert path.stat().st_size > 50

    def test_modify_firmware_missing_raises(self, tmp_settings):
        from app.schemas.firmware import Firmware
        from app.services.firmware_service import FirmwareService

        svc = FirmwareService(tmp_settings)
        new_fw = Firmware(name="new", filename="new.elf", archi="m3")
        with pytest.raises(FileNotFoundError):
            svc.modify_user_firmware("alice", "missing", new_fw, None)

    def test_modify_firmware_new_name_conflict_raises(self, tmp_settings):
        from app.schemas.firmware import Firmware
        from app.services.firmware_service import FirmwareService

        svc = FirmwareService(tmp_settings)
        svc.save_user_firmware(
            "alice",
            Firmware(name="fw1", filename="fw1.elf", archi="m3"),
            b"\x7fELF" + b"\x00" * 50,
        )
        svc.save_user_firmware(
            "alice",
            Firmware(name="fw2", filename="fw2.elf", archi="m3"),
            b"\x7fELF" + b"\x00" * 50,
        )
        new_fw = Firmware(name="fw2", filename="fw2.elf", archi="m3")
        with pytest.raises(ValueError, match="already exists"):
            svc.modify_user_firmware("alice", "fw1", new_fw, None)

    def test_modify_firmware_filename_changed(self, tmp_settings):
        from app.schemas.firmware import Firmware
        from app.services.firmware_service import FirmwareService

        svc = FirmwareService(tmp_settings)
        fw = Firmware(name="fw1", filename="old.elf", archi="m3")
        svc.save_user_firmware("alice", fw, b"\x7fELF" + b"\x00" * 50)
        new_fw = Firmware(name="fw1", filename="new.elf", archi="m3")
        svc.modify_user_firmware("alice", "fw1", new_fw, b"\x7fELF" + b"\x00" * 64)
        path = svc.get_firmware_file("alice", "fw1")
        assert path.name == "new.elf"


class TestFirmwareSizeGuard:
    def test_empty_upload_rejected(self, tmp_settings):
        from app.schemas.firmware import Firmware
        from app.services.firmware_service import FirmwareService

        svc = FirmwareService(tmp_settings)
        fw = Firmware(name="empty", filename="empty.elf", archi="m3")
        with pytest.raises(ValueError, match="empty"):
            svc.save_user_firmware("alice", fw, b"")
        assert svc.get_firmwares("alice") == []

    def test_oversized_upload_rejected(self, tmp_settings):
        from app.schemas.firmware import Firmware
        from app.services.firmware_service import FirmwareService

        tmp_settings.firmware_max_size_mb = 1
        svc = FirmwareService(tmp_settings)
        fw = Firmware(name="big", filename="big.bin", archi="m3")
        with pytest.raises(ValueError, match="limit of 1 MB"):
            svc.save_user_firmware("alice", fw, b"\x00" * (1024 * 1024 + 1))
