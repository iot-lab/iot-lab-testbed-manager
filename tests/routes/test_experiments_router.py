# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Coverage tests for experiments router.

Error branches, multipart parsing, node commands.
"""

import json
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.core.deps import (
    get_experiment_service,
    get_experiments_service,
    get_nodes_service,
)
from app.core.security import (
    get_admin_user,
    get_current_user,
    is_current_user_admin,
)
from app.main import app
from app.schemas.user import User

_USER = User(login="alice", email="a@b.com", status="active")
_ADMIN = User(login="admin", email="admin@b.com", status="active")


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
    app.dependency_overrides[get_admin_user] = lambda: (_ for _ in ()).throw(
        HTTPException(403, "Admin role required")
    )
    app.dependency_overrides[is_current_user_admin] = lambda: False
    return client


@pytest.fixture
def as_admin(client):
    app.dependency_overrides[get_current_user] = lambda: _ADMIN
    app.dependency_overrides[get_admin_user] = lambda: _ADMIN
    app.dependency_overrides[is_current_user_admin] = lambda: True
    return client


# ─── _err helper branches ────────────────────────────────────────────────────


class TestErrHelper:
    """Tests verifying _err maps exception types to HTTP status codes."""

    def test_permission_error_yields_403(self, as_user):
        svc = AsyncMock()
        svc.get_experiment.side_effect = PermissionError("not yours")
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.get("/experiments/42")
        assert r.status_code == 403

    def test_admission_refused_yields_403(self, as_user):
        """A submission refused by an admission rule of OAR is the user's
        limit, not a server error."""
        from app.clients.oar_client import AdmissionRefused

        svc = AsyncMock()
        svc.submit_experiment.side_effect = AdmissionRefused(
            "Error: you cannot have more than 2 waiting advance reservations."
        )
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.post(
            "/experiments",
            files={"experiment.json": ("experiment.json", b"{}", "application/json")},
        )
        assert r.status_code == 403
        assert "2 waiting advance reservations" in r.text

    def test_value_error_yields_400(self, as_user):
        svc = AsyncMock()
        svc.get_experiment.side_effect = ValueError("bad id")
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.get("/experiments/42")
        assert r.status_code == 400

    def test_file_not_found_yields_404(self, as_user):
        svc = AsyncMock()
        svc.get_experiment.side_effect = FileNotFoundError("not found")
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.get("/experiments/42")
        assert r.status_code == 404

    def test_runtime_error_yields_500(self, as_user):
        svc = AsyncMock()
        svc.get_experiment.side_effect = RuntimeError("unexpected")
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.get("/experiments/42")
        assert r.status_code == 500


# ─── list endpoints ──────────────────────────────────────────────────────────


class TestGetRunningExperiments:
    def test_500_on_exception(self, client):
        svc = AsyncMock()
        svc.get_running_experiments.side_effect = RuntimeError("oar error")
        app.dependency_overrides[get_experiments_service] = lambda: svc
        r = client.get("/experiments/running")
        assert r.status_code == 500


class TestGetExperiments:
    def test_500_on_exception(self, as_user):
        svc = AsyncMock()
        svc.get_user_experiments.side_effect = RuntimeError("oar error")
        app.dependency_overrides[get_experiments_service] = lambda: svc
        r = as_user.get("/experiments")
        assert r.status_code == 500

    def test_stopped_state_mapped_to_error(self, as_user):
        svc = AsyncMock()
        svc.get_user_experiments.return_value = []
        app.dependency_overrides[get_experiments_service] = lambda: svc
        r = as_user.get("/experiments", params={"state": "Stopped"})
        assert r.status_code == 200
        # The OAR query must include Error so user-stopped jobs are returned.
        assert svc.get_user_experiments.await_args.args[1] == "Stopped,Error"

    def test_state_without_stopped_unchanged(self, as_user):
        svc = AsyncMock()
        svc.get_user_experiments.return_value = []
        app.dependency_overrides[get_experiments_service] = lambda: svc
        r = as_user.get("/experiments", params={"state": "Running"})
        assert r.status_code == 200
        assert svc.get_user_experiments.await_args.args[1] == "Running"


class TestGetExperimentsTotal:
    def test_500_on_exception(self, as_user):
        svc = AsyncMock()
        svc.get_experiments_total_user.side_effect = RuntimeError("oar error")
        app.dependency_overrides[get_experiments_service] = lambda: svc
        r = as_user.get("/experiments/total")
        assert r.status_code == 500


class TestGetAllExperiments:
    def test_500_on_exception(self, as_admin):
        svc = AsyncMock()
        svc.get_experiments.side_effect = RuntimeError("oar error")
        app.dependency_overrides[get_experiments_service] = lambda: svc
        r = as_admin.get("/experiments/all")
        assert r.status_code == 500


class TestGetUserExperiments:
    def test_500_on_exception(self, as_admin):
        svc = AsyncMock()
        svc.get_user_experiments.side_effect = RuntimeError("oar error")
        app.dependency_overrides[get_experiments_service] = lambda: svc
        r = as_admin.get("/experiments/users/alice")
        assert r.status_code == 500


class TestGetExperimentsAllTotal:
    def test_500_on_exception(self, as_admin):
        svc = AsyncMock()
        svc.get_experiments_total.side_effect = RuntimeError("oar error")
        app.dependency_overrides[get_experiments_service] = lambda: svc
        r = as_admin.get("/experiments/total/all")
        assert r.status_code == 500


class TestGetExperimentsUserTotal:
    def test_500_on_exception(self, as_admin):
        svc = AsyncMock()
        svc.get_experiments_total_user.side_effect = RuntimeError("oar error")
        app.dependency_overrides[get_experiments_service] = lambda: svc
        r = as_admin.get("/experiments/total/users/alice")
        assert r.status_code == 500


# ─── single experiment endpoints ─────────────────────────────────────────────


class TestGetExperimentWstoken:
    def test_success(self, as_user):
        svc = AsyncMock()
        svc.get_experiment_wstoken.return_value = {"token": "abc"}
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.get("/experiments/42/token")
        assert r.status_code == 200

    def test_500_on_exception(self, as_user):
        svc = AsyncMock()
        svc.get_experiment_wstoken.side_effect = RuntimeError("error")
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.get("/experiments/42/token")
        assert r.status_code == 500


class TestGetExperimentArchive:
    def test_returns_file(self, as_user, tmp_path):
        archive = tmp_path / "exp_42.tar.gz"
        archive.write_bytes(b"fake archive")
        svc = AsyncMock()
        svc.get_experiment_archive.return_value = archive
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.get("/experiments/42/data")
        assert r.status_code == 200

    def test_404_on_not_found(self, as_user):
        svc = AsyncMock()
        svc.get_experiment_archive.side_effect = FileNotFoundError("missing")
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.get("/experiments/42/data")
        assert r.status_code == 404


class TestGetExperimentDeployment:
    def test_success(self, as_user):
        svc = AsyncMock()
        svc.get_experiment_deployment.return_value = {"grenoble": {"m3-1": "OK"}}
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.get("/experiments/42/deployment")
        assert r.status_code == 200

    def test_500_on_exception(self, as_user):
        svc = AsyncMock()
        svc.get_experiment_deployment.side_effect = RuntimeError("error")
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.get("/experiments/42/deployment")
        assert r.status_code == 500


def _m3_node(node_id: int, uid: str, site: str = "grenoble") -> dict[str, str]:
    """Properties of an M3 node: its uid is a hardware id, not its number"""
    return {
        "site": site,
        "archi": "m3:at86rf231",
        "uid": uid,
        "network_address": f"m3-{node_id}.{site}.iot-lab.info",
    }


class TestGetExperimentNodesIds:
    @pytest.mark.parametrize("uid", ["2354", "b564", ""])
    def test_id_of_the_node_name(self, as_user, uid):
        svc = AsyncMock()
        svc.get_experiment_nodes.return_value = [_m3_node(1, uid)]
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.get("/experiments/42/nodes_ids")
        assert r.status_code == 200
        # Java-compatible output: a per-site dict with archi -> range string.
        assert r.json() == {"items": [{"grenoble": {"m3": "1"}}]}

    def test_range_string_format(self, as_user):
        svc = AsyncMock()
        svc.get_experiment_nodes.return_value = [
            _m3_node(3, "b564"),
            _m3_node(1, "2354"),
            _m3_node(7, "9181"),
            _m3_node(2, "a093"),
        ]
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.get("/experiments/42/nodes_ids")
        assert r.status_code == 200
        assert r.json()["items"][0]["grenoble"]["m3"] == "1-3+7"

    def test_sites_and_archis(self, as_user):
        svc = AsyncMock()
        svc.get_experiment_nodes.return_value = [
            _m3_node(4, "c170"),
            _m3_node(12, "7906", site="lille"),
            {
                "site": "saclay",
                "archi": "st-lrwan1:sx1276",
                "uid": "",
                "network_address": "st-lrwan1-5.saclay.iot-lab.info",
            },
        ]
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.get("/experiments/42/nodes_ids")
        assert r.status_code == 200
        assert r.json()["items"] == [
            {"grenoble": {"m3": "4"}},
            {"lille": {"m3": "12"}},
            {"saclay": {"st-lrwan1": "5"}},
        ]

    def test_500_on_exception(self, as_user):
        svc = AsyncMock()
        svc.get_experiment_nodes.side_effect = RuntimeError("error")
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.get("/experiments/42/nodes_ids")
        assert r.status_code == 500


class TestGetExperimentNodes:
    def test_500_on_exception(self, as_user):
        svc = AsyncMock()
        svc.get_experiment_nodes.side_effect = RuntimeError("error")
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.get("/experiments/42/nodes")
        assert r.status_code == 500


# ─── submit experiment ────────────────────────────────────────────────────────


def _make_submit_multipart(exp_dict: dict, extra_files: dict | None = None):
    exp_json = json.dumps(exp_dict).encode()
    files = {"experiment.json": ("experiment.json", exp_json, "application/json")}
    if extra_files:
        for name, content in extra_files.items():
            files[name] = (name, content, "application/octet-stream")
    return files


class TestSubmitExperiment:
    _exp = {
        "name": "test",
        "duration": 60,
        "nodes": [],
        "firmwareassociations": [],
    }

    def test_success(self, as_user):
        svc = AsyncMock()
        svc.submit_experiment.return_value = {"id": 123}
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.post("/experiments", files=_make_submit_multipart(self._exp))
        assert r.status_code == 200
        assert r.json()["id"] == 123

    def test_missing_experiment_json_returns_400(self, as_user):
        svc = AsyncMock()
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.post(
            "/experiments",
            files={
                "firmware.elf": ("firmware.elf", b"\x7fELF", "application/octet-stream")
            },
        )
        assert r.status_code == 400

    def test_cli_part_name(self, as_user):
        """iotlab-experiment names the description new_exp.json: the part is
        found by content, and the firmware part is not mistaken for it."""
        svc = AsyncMock()
        svc.submit_experiment.return_value = {"id": 124}
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.post(
            "/experiments",
            files={
                "fw.elf": (
                    "fw.elf",
                    b"\x7fELF" + b"\x00" * 8,
                    "application/octet-stream",
                ),
                "new_exp.json": (
                    "new_exp.json",
                    json.dumps(self._exp).encode(),
                    "application/json",
                ),
            },
        )
        assert r.status_code == 200
        exp_json, fw_files, _ = svc.submit_experiment.call_args[0][:3]
        assert json.loads(exp_json) == self._exp
        assert list(fw_files) == ["fw.elf"]

    def test_500_on_exception(self, as_user):
        svc = AsyncMock()
        svc.submit_experiment.side_effect = RuntimeError("oar error")
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.post("/experiments", files=_make_submit_multipart(self._exp))
        assert r.status_code == 500

    def test_script_files_separated(self, as_user):
        """Scripts named in siteassociations.script are routed to script_files."""
        exp = {
            "name": "test",
            "duration": 60,
            "siteassociations": {"script": [{"scriptname": "start.sh"}]},
        }
        captured = []

        async def fake_submit(exp_json, fw_files, script_files, user):
            captured.append((fw_files, script_files))
            return {"id": 1}

        svc = AsyncMock()
        svc.submit_experiment.side_effect = fake_submit
        app.dependency_overrides[get_experiment_service] = lambda: svc
        files = _make_submit_multipart(
            exp, {"fw.elf": b"\x7fELF", "start.sh": b"#!/bin/sh"}
        )
        r = as_user.post("/experiments", files=files)
        assert r.status_code == 200
        fw_files, script_files = captured[0]
        assert "fw.elf" in fw_files
        assert "start.sh" in script_files

    def test_scriptconfig_files_separated(self, as_user):
        """Scripts in siteassociations.scriptconfig are also routed to script_files."""
        exp = {
            "name": "test",
            "duration": 60,
            "siteassociations": {"scriptconfig": [{"scriptconfigname": "config.json"}]},
        }
        captured = []

        async def fake_submit(exp_json, fw_files, script_files, user):
            captured.append((fw_files, script_files))
            return {"id": 1}

        svc = AsyncMock()
        svc.submit_experiment.side_effect = fake_submit
        app.dependency_overrides[get_experiment_service] = lambda: svc
        files = _make_submit_multipart(exp, {"config.json": b"{}"})
        r = as_user.post("/experiments", files=files)
        assert r.status_code == 200
        _, script_files = captured[0]
        assert "config.json" in script_files

    def test_invalid_exp_json_still_submits(self, as_user):
        """If experiment JSON is not valid JSON, script names set stays empty."""
        svc = AsyncMock()
        svc.submit_experiment.return_value = {"id": 1}
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.post(
            "/experiments",
            files={
                "experiment.json": ("experiment.json", b"not-json", "application/json")
            },
        )
        assert r.status_code == 200


class TestSubmitExperimentAsUser:
    def test_success_as_admin(self, as_admin):
        svc = AsyncMock()
        svc.submit_experiment.return_value = {"id": 456}
        app.dependency_overrides[get_experiment_service] = lambda: svc
        exp = {"name": "test", "duration": 60}
        r = as_admin.post(
            "/experiments/alice",
            files={
                "experiment.json": (
                    "experiment.json",
                    json.dumps(exp).encode(),
                    "application/json",
                )
            },
        )
        assert r.status_code == 200

    def test_missing_exp_json_returns_400(self, as_admin):
        svc = AsyncMock()
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_admin.post(
            "/experiments/alice",
            files={"fw.elf": ("fw.elf", b"\x7fELF", "application/octet-stream")},
        )
        assert r.status_code == 400

    def test_500_on_exception(self, as_admin):
        svc = AsyncMock()
        svc.submit_experiment.side_effect = RuntimeError("oar error")
        app.dependency_overrides[get_experiment_service] = lambda: svc
        exp = {"name": "test", "duration": 60}
        r = as_admin.post(
            "/experiments/alice",
            files={
                "experiment.json": (
                    "experiment.json",
                    json.dumps(exp).encode(),
                    "application/json",
                )
            },
        )
        assert r.status_code == 500


# ─── stop / reload ────────────────────────────────────────────────────────────


class TestStopExperiment:
    def test_500_on_exception(self, as_user):
        svc = AsyncMock()
        svc.stop_experiment.side_effect = RuntimeError("oar error")
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.delete("/experiments/42")
        assert r.status_code == 500


class TestReloadExperiment:
    def test_success(self, as_user):
        svc = AsyncMock()
        svc.reload_experiment.return_value = {"id": 42}
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.post("/experiments/42/reload", json={})
        assert r.status_code == 200

    def test_500_on_exception(self, as_user):
        svc = AsyncMock()
        svc.reload_experiment.side_effect = RuntimeError("oar error")
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.post("/experiments/42/reload", json={})
        assert r.status_code == 500


# ─── scripts ─────────────────────────────────────────────────────────────────


class TestParseMultipartNonFileField:
    """experiments.py:42 — the else branch when a form field has no read() method."""

    def test_plain_form_field_encoded_as_bytes(self, as_user):
        svc = AsyncMock()
        svc.run_experiment_scripts.return_value = {"grenoble": "ok"}
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.post(
            "/experiments/42/scripts/run",
            data={"siteassoc.json": '{"grenoble":[]}'},
        )
        assert r.status_code == 200


class TestRunExperimentScripts:
    def test_cli_part_names(self, as_user):
        """iotlab-experiment names the associations script.json and adds the
        script file under its own name."""
        svc = AsyncMock()
        svc.run_experiment_scripts.return_value = {"grenoble": "ok"}
        app.dependency_overrides[get_experiment_service] = lambda: svc
        assoc = {"script": [{"scriptname": "exp.sh", "sites": ["grenoble"]}]}
        r = as_user.post(
            "/experiments/42/scripts/run",
            files={
                "exp.sh": (
                    "exp.sh",
                    b"#!/bin/sh\necho hi\n",
                    "application/octet-stream",
                ),
                "script.json": (
                    "script.json",
                    json.dumps(assoc).encode(),
                    "application/json",
                ),
            },
        )
        assert r.status_code == 200
        args = svc.run_experiment_scripts.call_args[0]
        assert json.loads(args[1]) == assoc
        assert list(args[2]) == ["exp.sh"]

    def test_success(self, as_user):
        svc = AsyncMock()
        svc.run_experiment_scripts.return_value = {"grenoble": "ok"}
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.post(
            "/experiments/42/scripts/run",
            files={
                "siteassoc.json": (
                    "siteassoc.json",
                    b'{"grenoble":[]}',
                    "application/json",
                ),
                "start.sh": ("start.sh", b"#!/bin/sh", "application/octet-stream"),
            },
        )
        assert r.status_code == 200

    def test_missing_siteassoc_returns_400(self, as_user):
        svc = AsyncMock()
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.post(
            "/experiments/42/scripts/run",
            files={"start.sh": ("start.sh", b"#!/bin/sh", "application/octet-stream")},
        )
        assert r.status_code == 400

    def test_500_on_exception(self, as_user):
        svc = AsyncMock()
        svc.run_experiment_scripts.side_effect = RuntimeError("error")
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.post(
            "/experiments/42/scripts/run",
            files={"siteassoc.json": ("siteassoc.json", b"{}", "application/json")},
        )
        assert r.status_code == 500


class TestKillExperimentScripts:
    def test_success(self, as_user):
        svc = AsyncMock()
        svc.kill_experiment_scripts.return_value = {"grenoble": "ok"}
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.post("/experiments/42/scripts/kill", json={"sites": ["grenoble"]})
        assert r.status_code == 200
        svc.kill_experiment_scripts.assert_awaited_once_with(42, ["grenoble"], "alice")

    def test_bare_json_array_body(self, as_user):
        svc = AsyncMock()
        svc.kill_experiment_scripts.return_value = {}
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.post("/experiments/42/scripts/kill", json=["grenoble"])
        assert r.status_code == 200
        svc.kill_experiment_scripts.assert_awaited_once_with(42, ["grenoble"], "alice")

    def test_500_on_exception(self, as_user):
        svc = AsyncMock()
        svc.kill_experiment_scripts.side_effect = RuntimeError("error")
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.post("/experiments/42/scripts/kill", json={})
        assert r.status_code == 500


class TestGetExperimentScriptsStatus:
    def test_success(self, as_user):
        svc = AsyncMock()
        svc.get_experiment_scripts_status.return_value = {"grenoble": "running"}
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.post("/experiments/42/scripts/status", json={})
        assert r.status_code == 200

    def test_500_on_exception(self, as_user):
        svc = AsyncMock()
        svc.get_experiment_scripts_status.side_effect = RuntimeError("error")
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.post("/experiments/42/scripts/status", json={})
        assert r.status_code == 500


# ─── node commands ────────────────────────────────────────────────────────────


class TestSendCmdNodes:
    def test_success(self, as_user):
        svc = AsyncMock()
        svc.send_cmd_nodes.return_value = {"m3-1.grenoble": "OK"}
        app.dependency_overrides[get_nodes_service] = lambda: svc
        r = as_user.post("/experiments/42/nodes/start", json={"nodes": []})
        assert r.status_code == 200

    @pytest.mark.parametrize(
        "cmd",
        [
            "start",
            "stop",
            "reset",
            "debug-start",
            "debug-stop",
            "update-idle",
            "profile-reset",
        ],
    )
    def test_known_commands_are_forwarded(self, as_user, cmd):
        svc = AsyncMock()
        svc.send_cmd_nodes.return_value = {}
        app.dependency_overrides[get_nodes_service] = lambda: svc
        r = as_user.post(f"/experiments/42/nodes/{cmd}", json={"nodes": ["n1"]})
        assert r.status_code == 200
        svc.send_cmd_nodes.assert_awaited_once_with(42, "alice", cmd, ["n1"])

    def test_bare_json_array_body_like_the_java_api(self, as_user):
        svc = AsyncMock()
        svc.send_cmd_nodes.return_value = {}
        app.dependency_overrides[get_nodes_service] = lambda: svc
        r = as_user.post("/experiments/42/nodes/start", json=["n1", "n2"])
        assert r.status_code == 200
        svc.send_cmd_nodes.assert_awaited_once_with(42, "alice", "start", ["n1", "n2"])

    def test_missing_body_means_all_nodes(self, as_user):
        svc = AsyncMock()
        svc.send_cmd_nodes.return_value = {}
        app.dependency_overrides[get_nodes_service] = lambda: svc
        r = as_user.post("/experiments/42/nodes/start")
        assert r.status_code == 200
        svc.send_cmd_nodes.assert_awaited_once_with(42, "alice", "start", [])

    def test_flash_idle_is_mapped_to_update_idle(self, as_user):
        svc = AsyncMock()
        svc.send_cmd_nodes.return_value = {}
        app.dependency_overrides[get_nodes_service] = lambda: svc
        r = as_user.post("/experiments/42/nodes/flash-idle", json={"nodes": []})
        assert r.status_code == 200
        svc.send_cmd_nodes.assert_awaited_once_with(42, "alice", "update-idle", [])

    @pytest.mark.parametrize("cmd", ["cn-reset", "cn-update", "bogus"])
    def test_unknown_command_is_rejected(self, as_user, cmd):
        svc = AsyncMock()
        app.dependency_overrides[get_nodes_service] = lambda: svc
        r = as_user.post(f"/experiments/42/nodes/{cmd}", json={"nodes": []})
        assert r.status_code == 400
        assert "Invalid command" in r.json()["message"]
        svc.send_cmd_nodes.assert_not_awaited()

    def test_500_on_exception(self, as_user):
        svc = AsyncMock()
        svc.send_cmd_nodes.side_effect = RuntimeError("dispatch error")
        app.dependency_overrides[get_nodes_service] = lambda: svc
        r = as_user.post("/experiments/42/nodes/start", json={})
        assert r.status_code == 500


class TestSendCmdUpdateNodes:
    def test_success(self, as_user):
        svc = AsyncMock()
        svc.send_cmd_update_nodes.return_value = {"m3-1.grenoble": "OK"}
        app.dependency_overrides[get_nodes_service] = lambda: svc
        r = as_user.post(
            "/experiments/42/nodes/flash",
            files={
                "nodes.json": (
                    "nodes.json",
                    b'["m3-1.grenoble.iot-lab.info"]',
                    "application/json",
                ),
                "fw.elf": (
                    "fw.elf",
                    b"\x7fELF" + b"\x00" * 50,
                    "application/octet-stream",
                ),
            },
        )
        assert r.status_code == 200

    def test_missing_firmware_returns_400(self, as_user):
        svc = AsyncMock()
        app.dependency_overrides[get_nodes_service] = lambda: svc
        r = as_user.post(
            "/experiments/42/nodes/flash",
            files={"nodes.json": ("nodes.json", b"[]", "application/json")},
        )
        assert r.status_code == 400

    def test_portal_field_names(self, as_user):
        """The webportal names the nodes part experiment<id>.json."""
        svc = AsyncMock()
        svc.send_cmd_update_nodes.return_value = {}
        app.dependency_overrides[get_nodes_service] = lambda: svc
        r = as_user.post(
            "/experiments/42/nodes/flash",
            data={"experiment42.json": '["m3-1.grenoble.iot-lab.info"]'},
            files={
                "firmware.bin": (
                    "firmware.bin",
                    b"\x7fELF" + b"\x00" * 50,
                    "application/octet-stream",
                )
            },
        )
        assert r.status_code == 200
        args = svc.send_cmd_update_nodes.call_args
        assert args[0][2] == "firmware.bin"
        assert args[0][4] == ["m3-1.grenoble.iot-lab.info"]

    def test_no_nodes_json_uses_empty_list(self, as_user):
        svc = AsyncMock()
        svc.send_cmd_update_nodes.return_value = {}
        app.dependency_overrides[get_nodes_service] = lambda: svc
        r = as_user.post(
            "/experiments/42/nodes/flash",
            files={
                "fw.elf": (
                    "fw.elf",
                    b"\x7fELF" + b"\x00" * 50,
                    "application/octet-stream",
                )
            },
        )
        assert r.status_code == 200
        args = svc.send_cmd_update_nodes.call_args
        assert args[0][2] == "fw.elf"
        assert args[0][4] == []

    def test_500_on_exception(self, as_user):
        svc = AsyncMock()
        svc.send_cmd_update_nodes.side_effect = RuntimeError("dispatch error")
        app.dependency_overrides[get_nodes_service] = lambda: svc
        r = as_user.post(
            "/experiments/42/nodes/flash",
            files={
                "fw.elf": (
                    "fw.elf",
                    b"\x7fELF" + b"\x00" * 50,
                    "application/octet-stream",
                )
            },
        )
        assert r.status_code == 500


class TestSendCmdUpdateNodesBinary:
    def _flash_json(self):
        return json.dumps(
            {"nodes": ["m3-1.grenoble.iot-lab.info"], "offset": 4096}
        ).encode()

    def test_success(self, as_user):
        svc = AsyncMock()
        svc.send_cmd_update_binary_nodes.return_value = {"m3-1.grenoble": "OK"}
        app.dependency_overrides[get_nodes_service] = lambda: svc
        r = as_user.post(
            "/experiments/42/nodes/flash/binary",
            files={
                "flashbinaryfirmware.json": (
                    "flashbinaryfirmware.json",
                    self._flash_json(),
                    "application/json",
                ),
                "fw.elf": (
                    "fw.elf",
                    b"\x7fELF" + b"\x00" * 50,
                    "application/octet-stream",
                ),
            },
        )
        assert r.status_code == 200

    def test_missing_json_uses_defaults(self, as_user):
        """No JSON part: all experiment nodes, offset 0 (Java behaviour)."""
        svc = AsyncMock()
        svc.send_cmd_update_binary_nodes.return_value = {}
        app.dependency_overrides[get_nodes_service] = lambda: svc
        r = as_user.post(
            "/experiments/42/nodes/flash/binary",
            files={"fw.bin": ("fw.bin", b"\x7fELF", "application/octet-stream")},
        )
        assert r.status_code == 200
        flash_fw = svc.send_cmd_update_binary_nodes.call_args[0][4]
        assert flash_fw.nodes == []
        assert flash_fw.offset == 0

    def test_cli_field_names(self, as_user):
        """The CLI names the flash config part experiment.json."""
        svc = AsyncMock()
        svc.send_cmd_update_binary_nodes.return_value = {}
        app.dependency_overrides[get_nodes_service] = lambda: svc
        r = as_user.post(
            "/experiments/42/nodes/flash/binary",
            files={
                "experiment.json": (
                    "experiment.json",
                    self._flash_json(),
                    "application/json",
                ),
                "fw.bin": ("fw.bin", b"\x00\x01", "application/octet-stream"),
            },
        )
        assert r.status_code == 200
        args = svc.send_cmd_update_binary_nodes.call_args
        assert args[0][2] == "fw.bin"
        assert args[0][4].nodes == ["m3-1.grenoble.iot-lab.info"]
        assert args[0][4].offset == 4096

    def test_missing_firmware_returns_400(self, as_user):
        svc = AsyncMock()
        app.dependency_overrides[get_nodes_service] = lambda: svc
        r = as_user.post(
            "/experiments/42/nodes/flash/binary",
            files={
                "flashbinaryfirmware.json": (
                    "flashbinaryfirmware.json",
                    self._flash_json(),
                    "application/json",
                )
            },
        )
        assert r.status_code == 400

    def test_500_on_exception(self, as_user):
        svc = AsyncMock()
        svc.send_cmd_update_binary_nodes.side_effect = RuntimeError("dispatch error")
        app.dependency_overrides[get_nodes_service] = lambda: svc
        r = as_user.post(
            "/experiments/42/nodes/flash/binary",
            files={
                "flashbinaryfirmware.json": (
                    "flashbinaryfirmware.json",
                    self._flash_json(),
                    "application/json",
                ),
                "fw.elf": (
                    "fw.elf",
                    b"\x7fELF" + b"\x00" * 50,
                    "application/octet-stream",
                ),
            },
        )
        assert r.status_code == 500


class TestSendFirmwareUpdateNodes:
    def test_success(self, as_user):
        svc = AsyncMock()
        svc.send_firmware_update_nodes.return_value = {"m3-1.grenoble": "OK"}
        app.dependency_overrides[get_nodes_service] = lambda: svc
        r = as_user.post("/experiments/42/nodes/flash/myfw", json={"nodes": []})
        assert r.status_code == 200

    def test_bare_json_array_body(self, as_user):
        svc = AsyncMock()
        svc.send_firmware_update_nodes.return_value = {}
        app.dependency_overrides[get_nodes_service] = lambda: svc
        r = as_user.post("/experiments/42/nodes/flash/myfw", json=["n1"])
        assert r.status_code == 200
        svc.send_firmware_update_nodes.assert_awaited_once_with(
            42, "alice", "myfw", ["n1"]
        )

    def test_500_on_exception(self, as_user):
        svc = AsyncMock()
        svc.send_firmware_update_nodes.side_effect = RuntimeError("dispatch error")
        app.dependency_overrides[get_nodes_service] = lambda: svc
        r = as_user.post("/experiments/42/nodes/flash/myfw", json={})
        assert r.status_code == 500


class TestSendCmdProfileNodes:
    def test_success(self, as_user):
        svc = AsyncMock()
        svc.send_cmd_profile_nodes.return_value = {"m3-1.grenoble": "OK"}
        app.dependency_overrides[get_nodes_service] = lambda: svc
        r = as_user.post(
            "/experiments/42/nodes/monitoring/myprofile", json={"nodes": []}
        )
        assert r.status_code == 200

    def test_bare_json_array_body(self, as_user):
        svc = AsyncMock()
        svc.send_cmd_profile_nodes.return_value = {}
        app.dependency_overrides[get_nodes_service] = lambda: svc
        r = as_user.post("/experiments/42/nodes/monitoring/myprofile", json=["n1"])
        assert r.status_code == 200
        svc.send_cmd_profile_nodes.assert_awaited_once_with(
            42, "alice", "myprofile", ["n1"]
        )

    def test_500_on_exception(self, as_user):
        svc = AsyncMock()
        svc.send_cmd_profile_nodes.side_effect = RuntimeError("dispatch error")
        app.dependency_overrides[get_nodes_service] = lambda: svc
        r = as_user.post("/experiments/42/nodes/monitoring/myprofile", json={})
        assert r.status_code == 500


class TestSendLoadProfileNodes:
    def test_success(self, as_user):
        svc = AsyncMock()
        svc.send_load_profile_nodes.return_value = {"m3-1.grenoble": "OK"}
        app.dependency_overrides[get_nodes_service] = lambda: svc
        r = as_user.post(
            "/experiments/42/nodes/monitoring",
            files={
                "nodes.json": ("nodes.json", b"[]", "application/json"),
                "profile.json": (
                    "profile.json",
                    b'{"profilename":"p","nodearch":"m3"}',
                    "application/json",
                ),
            },
        )
        assert r.status_code == 200

    def test_missing_profile_returns_400(self, as_user):
        svc = AsyncMock()
        app.dependency_overrides[get_nodes_service] = lambda: svc
        r = as_user.post(
            "/experiments/42/nodes/monitoring",
            files={"nodes.json": ("nodes.json", b"[]", "application/json")},
        )
        assert r.status_code == 400

    def test_portal_field_names(self, as_user):
        """The webportal names the nodes part experiment<id>.json."""
        svc = AsyncMock()
        svc.send_cmd_update_nodes.return_value = {}
        app.dependency_overrides[get_nodes_service] = lambda: svc
        r = as_user.post(
            "/experiments/42/nodes/flash",
            data={"experiment42.json": '["m3-1.grenoble.iot-lab.info"]'},
            files={
                "firmware.bin": (
                    "firmware.bin",
                    b"\x7fELF" + b"\x00" * 50,
                    "application/octet-stream",
                )
            },
        )
        assert r.status_code == 200
        args = svc.send_cmd_update_nodes.call_args
        assert args[0][2] == "firmware.bin"
        assert args[0][4] == ["m3-1.grenoble.iot-lab.info"]

    def test_no_nodes_json_uses_empty_list(self, as_user):
        svc = AsyncMock()
        svc.send_load_profile_nodes.return_value = {}
        app.dependency_overrides[get_nodes_service] = lambda: svc
        r = as_user.post(
            "/experiments/42/nodes/monitoring",
            files={
                "profile.json": (
                    "profile.json",
                    b'{"profilename":"p","nodearch":"m3"}',
                    "application/json",
                )
            },
        )
        assert r.status_code == 200
        args = svc.send_load_profile_nodes.call_args
        assert args[0][3] == []

    def test_500_on_exception(self, as_user):
        svc = AsyncMock()
        svc.send_load_profile_nodes.side_effect = RuntimeError("dispatch error")
        app.dependency_overrides[get_nodes_service] = lambda: svc
        r = as_user.post(
            "/experiments/42/nodes/monitoring",
            files={"profile.json": ("profile.json", b"{}", "application/json")},
        )
        assert r.status_code == 500


class TestAdminFlag:
    """Admins may read/stop other users' experiments (Java isUserInRole)."""

    def test_token_as_admin_passes_admin_flag(self, as_admin):
        svc = AsyncMock()
        svc.get_experiment_wstoken.return_value = {"token": "t"}
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_admin.get("/experiments/42/token")
        assert r.status_code == 200
        assert svc.get_experiment_wstoken.call_args[0][2] is True

    def test_token_as_user_passes_false(self, as_user):
        svc = AsyncMock()
        svc.get_experiment_wstoken.return_value = {"token": "t"}
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = as_user.get("/experiments/42/token")
        assert r.status_code == 200
        assert svc.get_experiment_wstoken.call_args[0][2] is False

    def test_get_experiment_as_admin(self, as_admin):
        svc = AsyncMock()
        svc.get_experiment.return_value = {"id": 42}
        app.dependency_overrides[get_experiment_service] = lambda: svc
        assert as_admin.get("/experiments/42").status_code == 200
        assert svc.get_experiment.call_args[0][2] is True

    def test_stop_experiment_as_admin(self, as_admin):
        svc = AsyncMock()
        svc.stop_experiment.return_value = {}
        app.dependency_overrides[get_experiment_service] = lambda: svc
        assert as_admin.delete("/experiments/42").status_code == 200
        assert svc.stop_experiment.call_args[0][2] is True
