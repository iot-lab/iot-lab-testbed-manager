# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for Firmware schema."""

import pytest

from app.schemas.firmware import Firmware


class TestFirmware:
    def test_valid_firmware(self):
        from app.schemas.common import ResourceType

        Firmware(
            name="test", filename="test.elf", archi="m3", type=ResourceType.userdefined
        ).validate_fields()

    def test_invalid_firmware_name_path_traversal(self):
        with pytest.raises(ValueError, match="Invalid firmware name"):
            Firmware(name="test/../evil", filename="test.elf").validate_fields()

    def test_invalid_firmware_filename(self):
        with pytest.raises(ValueError, match="Invalid firmware file name"):
            Firmware(name="test", filename="bad file.bin").validate_fields()

    def test_missing_name(self):
        with pytest.raises(ValueError, match="Invalid firmware name"):
            Firmware(filename="test.elf").validate_fields()

    def test_missing_filename(self):
        with pytest.raises(ValueError, match="Invalid firmware file name"):
            Firmware(name="test").validate_fields()

    def test_missing_type_raises(self):
        with pytest.raises(ValueError, match="Invalid firmware type"):
            Firmware(name="test", filename="test.elf").validate_fields()


class TestFirmwareArchi:
    def test_accepts_archi_outside_enum(self):
        fw = Firmware.model_validate_json(
            '{"name": "fw", "filename": "fw.elf", "archi": "zigduino"}'
        )
        assert fw.archi == "zigduino"
