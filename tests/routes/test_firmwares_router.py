# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Coverage tests for firmwares router — upload, download, error branches."""

from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.core.deps import get_firmware_service
from app.core.security import get_current_user
from app.main import app
from app.schemas.common import ResourceType
from app.schemas.firmware import Firmware
from app.schemas.user import User

_USER = User(login="alice", email="a@b.com", status="active")


@pytest.fixture(autouse=True)
def clear_overrides():
    yield
    app.dependency_overrides.clear()


@pytest.fixture
def client():
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def as_user(client):
    app.dependency_overrides[get_current_user] = lambda: _USER
    return client


class TestCheckFirmwareFormat:
    def test_elf_detected(self, as_user):
        svc = MagicMock()
        svc.detect_format.return_value = "elf"
        app.dependency_overrides[get_firmware_service] = lambda: svc
        r = as_user.post(
            "/firmwares/checker",
            files={
                "firmware.elf": (
                    "firmware.elf",
                    b"\x7fELF" + b"\x00" * 50,
                    "application/octet-stream",
                )
            },
        )
        assert r.status_code == 200
        assert r.json()["format"] == "elf"

    def test_missing_file_returns_400(self, as_user):
        svc = MagicMock()
        app.dependency_overrides[get_firmware_service] = lambda: svc
        r = as_user.post("/firmwares/checker", data={})
        assert r.status_code == 400

    def test_500_on_exception(self, as_user):
        svc = MagicMock()
        svc.detect_format.side_effect = RuntimeError("format error")
        app.dependency_overrides[get_firmware_service] = lambda: svc
        r = as_user.post(
            "/firmwares/checker",
            files={
                "firmware.elf": (
                    "firmware.elf",
                    b"\x7fELF" + b"\x00" * 50,
                    "application/octet-stream",
                )
            },
        )
        assert r.status_code == 500

    def test_no_auth(self, client):
        r = client.post(
            "/firmwares/checker",
            files={"f": ("f.elf", b"\x7fELF", "application/octet-stream")},
        )
        assert r.status_code == 401


class TestGetFirmwareFile:
    def test_returns_file(self, as_user, tmp_path):
        fw_file = tmp_path / "test.elf"
        fw_file.write_bytes(b"\x7fELF" + b"\x00" * 50)
        svc = MagicMock()
        svc.get_firmware_file.return_value = fw_file
        app.dependency_overrides[get_firmware_service] = lambda: svc
        r = as_user.get("/firmwares/test/file")
        assert r.status_code == 200

    def test_404_on_not_found(self, as_user):
        svc = MagicMock()
        svc.get_firmware_file.side_effect = FileNotFoundError("missing")
        app.dependency_overrides[get_firmware_service] = lambda: svc
        r = as_user.get("/firmwares/missing/file")
        assert r.status_code == 404

    def test_500_on_exception(self, as_user):
        svc = MagicMock()
        svc.get_firmware_file.side_effect = RuntimeError("io error")
        app.dependency_overrides[get_firmware_service] = lambda: svc
        r = as_user.get("/firmwares/test/file")
        assert r.status_code == 500


class TestGetFirmware:
    def test_500_on_exception(self, as_user):
        svc = MagicMock()
        svc.get_firmware.side_effect = RuntimeError("io error")
        app.dependency_overrides[get_firmware_service] = lambda: svc
        r = as_user.get("/firmwares/test")
        assert r.status_code == 500

    def test_400_on_value_error(self, as_user):
        svc = MagicMock()
        svc.get_firmware.side_effect = ValueError("bad name")
        app.dependency_overrides[get_firmware_service] = lambda: svc
        r = as_user.get("/firmwares/test")
        assert r.status_code == 400


class TestGetFirmwares:
    def test_500_on_exception(self, as_user):
        svc = MagicMock()
        svc.get_firmwares.side_effect = RuntimeError("io error")
        app.dependency_overrides[get_firmware_service] = lambda: svc
        r = as_user.get("/firmwares")
        assert r.status_code == 500


class TestSaveFirmware:
    def _multipart(self, meta_json: bytes, file_content: bytes):
        return {
            "firmware.json": ("firmware.json", meta_json, "application/json"),
            "firmware.elf": ("firmware.elf", file_content, "application/octet-stream"),
        }

    def test_save_success(self, as_user):
        svc = MagicMock()
        svc.save_user_firmware.return_value = Firmware(
            name="test", filename="test.elf", archi="m3"
        )
        app.dependency_overrides[get_firmware_service] = lambda: svc
        import json

        meta = json.dumps(
            {"name": "test", "filename": "test.elf", "archi": "m3"}
        ).encode()
        r = as_user.post(
            "/firmwares", files=self._multipart(meta, b"\x7fELF" + b"\x00" * 50)
        )
        assert r.status_code == 200
        assert r.json()["name"] == "test"

    def test_save_success_json_as_form_data_field(self, as_user):
        """firmware.json sent as plain form data (no read method).

        Hits the else branch.
        """
        import json

        svc = MagicMock()
        svc.save_user_firmware.return_value = Firmware(
            name="test", filename="test.elf", archi="m3"
        )
        app.dependency_overrides[get_firmware_service] = lambda: svc
        meta = json.dumps({"name": "test", "filename": "test.elf", "archi": "m3"})
        r = as_user.post(
            "/firmwares",
            data={"firmware.json": meta},
            files={
                "firmware.elf": (
                    "firmware.elf",
                    b"\x7fELF" + b"\x00" * 50,
                    "application/octet-stream",
                )
            },
        )
        assert r.status_code == 200

    def test_missing_metadata_returns_400(self, as_user):
        svc = MagicMock()
        app.dependency_overrides[get_firmware_service] = lambda: svc
        r = as_user.post(
            "/firmwares",
            files={
                "firmware.elf": ("firmware.elf", b"\x7fELF", "application/octet-stream")
            },
        )
        assert r.status_code == 400

    def test_400_on_value_error(self, as_user):
        svc = MagicMock()
        svc.save_user_firmware.side_effect = ValueError("already exists")
        app.dependency_overrides[get_firmware_service] = lambda: svc
        import json

        meta = json.dumps(
            {"name": "dup", "filename": "dup.elf", "archi": "m3"}
        ).encode()
        r = as_user.post(
            "/firmwares", files=self._multipart(meta, b"\x7fELF" + b"\x00" * 50)
        )
        assert r.status_code == 400

    def test_500_on_exception(self, as_user):
        svc = MagicMock()
        svc.save_user_firmware.side_effect = RuntimeError("io error")
        app.dependency_overrides[get_firmware_service] = lambda: svc
        import json

        meta = json.dumps({"name": "fw", "filename": "fw.elf", "archi": "m3"}).encode()
        r = as_user.post(
            "/firmwares", files=self._multipart(meta, b"\x7fELF" + b"\x00" * 50)
        )
        assert r.status_code == 500


class TestModifyFirmware:
    def _multipart(self, meta_json: bytes):
        return {"firmware.json": ("firmware.json", meta_json, "application/json")}

    def test_modify_success(self, as_user):
        svc = MagicMock()
        svc.modify_user_firmware.return_value = None
        app.dependency_overrides[get_firmware_service] = lambda: svc
        import json

        meta = json.dumps(
            {"name": "new", "filename": "new.elf", "archi": "m3"}
        ).encode()
        r = as_user.put("/firmwares/old", files=self._multipart(meta))
        assert r.status_code == 200

    def test_missing_metadata_returns_400(self, as_user):
        svc = MagicMock()
        app.dependency_overrides[get_firmware_service] = lambda: svc
        r = as_user.put(
            "/firmwares/old",
            files={
                "firmware.elf": ("firmware.elf", b"\x7fELF", "application/octet-stream")
            },
        )
        assert r.status_code == 400

    def test_404_on_not_found(self, as_user):
        svc = MagicMock()
        svc.modify_user_firmware.side_effect = FileNotFoundError("missing")
        app.dependency_overrides[get_firmware_service] = lambda: svc
        import json

        meta = json.dumps(
            {"name": "new", "filename": "new.elf", "archi": "m3"}
        ).encode()
        r = as_user.put("/firmwares/missing", files=self._multipart(meta))
        assert r.status_code == 404

    def test_400_on_value_error(self, as_user):
        svc = MagicMock()
        svc.modify_user_firmware.side_effect = ValueError("conflict")
        app.dependency_overrides[get_firmware_service] = lambda: svc
        import json

        meta = json.dumps(
            {"name": "conflict", "filename": "c.elf", "archi": "m3"}
        ).encode()
        r = as_user.put("/firmwares/old", files=self._multipart(meta))
        assert r.status_code == 400

    def test_500_on_exception(self, as_user):
        svc = MagicMock()
        svc.modify_user_firmware.side_effect = RuntimeError("io error")
        app.dependency_overrides[get_firmware_service] = lambda: svc
        import json

        meta = json.dumps({"name": "fw", "filename": "fw.elf", "archi": "m3"}).encode()
        r = as_user.put("/firmwares/fw", files=self._multipart(meta))
        assert r.status_code == 500


class TestDeleteFirmware:
    def test_400_on_value_error(self, as_user):
        svc = MagicMock()
        svc.delete_user_firmware.side_effect = ValueError("bad name")
        app.dependency_overrides[get_firmware_service] = lambda: svc
        r = as_user.delete("/firmwares/test")
        assert r.status_code == 400

    def test_500_on_exception(self, as_user):
        svc = MagicMock()
        svc.delete_user_firmware.side_effect = RuntimeError("io error")
        app.dependency_overrides[get_firmware_service] = lambda: svc
        r = as_user.delete("/firmwares/test")
        assert r.status_code == 500


class TestCheckerPortalUpload:
    def test_data_url_string_field(self, as_user):
        """The webportal posts the readAsDataURL result as a plain field."""
        import base64

        svc = MagicMock()
        svc.detect_format.return_value = "elf"
        app.dependency_overrides[get_firmware_service] = lambda: svc
        data_url = (
            "data:application/octet-stream;base64,"
            + base64.b64encode(b"\x7fELF" + b"\x00" * 8).decode()
        )
        r = as_user.post("/firmwares/checker", files={"firmware.bin": (None, data_url)})
        assert r.status_code == 200
        assert r.json() == {"format": "elf"}
        assert svc.detect_format.call_args[0][0] == data_url.encode()


class TestCheckerLargeUpload:
    def test_data_url_over_one_mebibyte(self, as_user):
        """Starlette caps form fields at 1 MiB by default; a 2 MB ELF as a
        data URL is 2.7 MB and must still be accepted."""
        import base64

        svc = MagicMock()
        svc.detect_format.return_value = "elf"
        app.dependency_overrides[get_firmware_service] = lambda: svc
        payload = b"\x7fELF" + b"\x00" * (2 * 1024 * 1024)
        data_url = (
            "data:application/octet-stream;base64," + base64.b64encode(payload).decode()
        )
        r = as_user.post("/firmwares/checker", files={"firmware.bin": (None, data_url)})
        assert r.status_code == 200

    def test_part_over_limit_is_a_400(self, as_user, monkeypatch):
        """A part above the configured limit is refused with 400, not 500."""
        from app.core import forms

        monkeypatch.setattr(forms, "form_part_limit", lambda: 1024)
        svc = MagicMock()
        app.dependency_overrides[get_firmware_service] = lambda: svc
        r = as_user.post(
            "/firmwares/checker", files={"firmware.bin": (None, "x" * 2048)}
        )
        assert r.status_code == 400
        assert "exceeded" in r.json()["message"]


class TestListShape:
    def test_list_is_bare_array(self, as_user):
        """The webportal reads the list directly (no items wrapper), like Java."""
        svc = MagicMock()
        svc.get_firmwares.return_value = [
            Firmware(name="fw", filename="fw.elf", type=ResourceType.userdefined)
        ]
        app.dependency_overrides[get_firmware_service] = lambda: svc
        r = as_user.get("/firmwares")
        assert r.status_code == 200
        assert isinstance(r.json(), list)
        assert r.json()[0]["name"] == "fw"
