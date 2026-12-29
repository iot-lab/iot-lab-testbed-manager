# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Firmware CRUD + format detection — filesystem-backed."""

import json
import logging
import shutil
from pathlib import Path

from app.core.config import Settings
from app.schemas.common import ResourceType
from app.schemas.firmware import Firmware
from app.utils.firmware import (
    check_firmware_size,
    decode_base64_bytes,
    decode_base64_if_needed,
    detect_format_bytes,
)

logger = logging.getLogger(__name__)


def _user_fw_dir(settings: Settings, user_login: str) -> Path:
    d = Path(settings.experiments_home_path) / user_login / settings.firmwares_path
    d.mkdir(parents=True, exist_ok=True)
    return d


def _predefined_fw_dir(settings: Settings) -> Path:
    d = Path(settings.experiments_home_path) / settings.firmwares_path
    d.mkdir(parents=True, exist_ok=True)
    return d


def _read_firmware_meta(fw_dir: Path, fw_name: str) -> Firmware:
    d = fw_dir / fw_name
    meta_file = d / f"{fw_name}.json"
    if not d.exists() or not meta_file.exists():
        raise FileNotFoundError(f"Firmware {fw_name} doesn't exist")
    data = json.loads(meta_file.read_text())
    return Firmware.model_validate(data)


def _read_firmware_file(fw_dir: Path, fw_name: str) -> Path:
    meta = _read_firmware_meta(fw_dir, fw_name)
    fw_file = fw_dir / fw_name / (meta.filename or fw_name)
    if not fw_file.exists():
        raise FileNotFoundError(f"Firmware file {fw_file} doesn't exist")
    return fw_file


def _write_firmware(
    fw_dir: Path, fw_name: str, firmware: Firmware, content: bytes
) -> None:
    fw_subdir = fw_dir / fw_name
    fw_subdir.mkdir(parents=True, exist_ok=True)
    fw_file = fw_subdir / (firmware.filename or fw_name)
    fw_file.write_bytes(content)
    decode_base64_if_needed(fw_file)
    meta_file = fw_subdir / f"{fw_name}.json"
    meta_file.write_text(firmware.model_dump_json(exclude_none=True))


class FirmwareService:
    def __init__(self, settings: Settings):
        self._settings = settings

    def _user_dir(self, user_login: str) -> Path:
        return _user_fw_dir(self._settings, user_login)

    def _predefined_dir(self) -> Path:
        return _predefined_fw_dir(self._settings)

    def check_size(self, content: bytes) -> None:
        """Size/non-empty guard on the decoded firmware bytes."""
        check_firmware_size(
            decode_base64_bytes(content), self._settings.firmware_max_size_mb
        )

    def detect_format(self, content: bytes) -> str:
        decoded = decode_base64_bytes(content)
        return detect_format_bytes(decoded).value.lower()

    def get_firmware(self, user_login: str, fw_name: str) -> Firmware:
        for fw_dir in (self._user_dir(user_login), self._predefined_dir()):
            try:
                return _read_firmware_meta(fw_dir, fw_name)
            except FileNotFoundError:
                continue
        raise FileNotFoundError(f"Firmware {fw_name} doesn't exist")

    def get_firmware_file(self, user_login: str, fw_name: str) -> Path:
        for fw_dir in (self._user_dir(user_login), self._predefined_dir()):
            try:
                return _read_firmware_file(fw_dir, fw_name)
            except FileNotFoundError:
                continue
        raise FileNotFoundError(f"Firmware {fw_name} doesn't exist")

    def get_firmwares(
        self,
        user_login: str,
        resource_type: ResourceType = ResourceType.all,
        archi: str | None = None,
    ) -> list[Firmware]:
        all_fw: list[Firmware] = []
        for fw_dir, rtype in (
            (self._user_dir(user_login), ResourceType.userdefined),
            (self._predefined_dir(), ResourceType.predefined),
        ):
            if not fw_dir.exists():
                continue
            for sub in fw_dir.iterdir():
                if not sub.is_dir():
                    continue
                meta_file = sub / f"{sub.name}.json"
                if not meta_file.exists():
                    continue
                try:
                    data = json.loads(meta_file.read_text())
                    fw = Firmware.model_validate(data)
                    fw.type = rtype
                    if archi and fw.archi != archi:
                        continue
                    if resource_type not in (ResourceType.all, rtype):
                        continue
                    all_fw.append(fw)
                except Exception as exc:  # noqa: BLE001 - list the valid ones
                    logger.warning(
                        "Skipping invalid firmware meta %s: %s", meta_file, exc
                    )
        return all_fw

    def save_user_firmware(
        self, user_login: str, firmware: Firmware, content: bytes
    ) -> Firmware:
        firmware.type = ResourceType.userdefined
        firmware.validate_fields()
        self.check_size(content)
        existing = self.get_firmwares(user_login)
        if any(fw.name == firmware.name for fw in existing):
            raise ValueError("Firmware already exists")
        _write_firmware(
            self._user_dir(user_login), firmware.name or "", firmware, content
        )
        return firmware

    def save_predefined_firmware(self, firmware: Firmware, content: bytes) -> Firmware:
        firmware.type = ResourceType.predefined
        firmware.validate_fields()
        self.check_size(content)
        _write_firmware(self._predefined_dir(), firmware.name or "", firmware, content)
        return firmware

    def modify_user_firmware(
        self,
        user_login: str,
        old_name: str,
        new_firmware: Firmware,
        new_content: bytes | None,
    ) -> None:
        new_firmware.type = ResourceType.userdefined
        new_firmware.validate_fields()
        if new_content is not None:
            self.check_size(new_content)
        existing = self.get_firmwares(user_login)
        if not any(fw.name == old_name for fw in existing):
            raise FileNotFoundError("Firmware doesn't exist")
        if old_name != new_firmware.name and any(
            fw.name == new_firmware.name for fw in existing
        ):
            raise ValueError(f"Firmware {new_firmware.name} already exists")

        user_dir = self._user_dir(user_login)
        name = new_firmware.name or old_name
        old_dir = user_dir / old_name
        new_dir = user_dir / name
        renamed = new_dir != old_dir
        if renamed:
            # not a firmware before its description, which is written last: the
            # old one is there until then
            shutil.copytree(old_dir, new_dir, dirs_exist_ok=True)

        if new_content is not None:
            # Get old file to remove if filename changed
            meta = _read_firmware_meta(user_dir, old_name)
            if meta.filename != new_firmware.filename:
                old_fw_file = new_dir / (meta.filename or "")
                old_fw_file.unlink(missing_ok=True)
            _write_firmware(user_dir, name, new_firmware, new_content)
        else:
            meta_file = new_dir / f"{name}.json"
            meta_file.write_text(new_firmware.model_dump_json(exclude_none=True))

        if renamed:
            (new_dir / f"{old_name}.json").unlink(missing_ok=True)
            shutil.rmtree(old_dir, ignore_errors=True)

    def delete_user_firmware(self, user_login: str, fw_name: str) -> None:
        fw_dir = self._user_dir(user_login) / fw_name
        if not fw_dir.exists():
            raise FileNotFoundError(f"Firmware {fw_name} doesn't exist")
        shutil.rmtree(fw_dir)
