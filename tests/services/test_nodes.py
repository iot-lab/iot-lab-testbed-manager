# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for NodesService and _check_cmd_nodes helper."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest


@pytest.fixture
def oar_client():
    return AsyncMock()


@pytest.fixture
def nodes_settings(tmp_path):
    s = MagicMock()
    s.experiments_home_path = str(tmp_path)
    s.experiments_profiles_path = "profiles"
    s.firmwares_path = "firmwares"
    s.firmware_max_size_mb = 16
    s.site_manager_map = {"grenoble": "http://grenoble.iot-lab.info"}
    return s


def _make_job(user="alice", state="Running", nodes=None):
    from app.schemas.oar import JobDetails

    job = JobDetails()
    job.user = user
    job.state = state
    job.nodes = set(nodes or ["m3-1.grenoble.iot-lab.info"])
    return job


def _make_nodes_service(oar_client, nodes_settings):
    from app.services.nodes_service import NodesService

    return NodesService(oar_client, nodes_settings)


class TestCheckCmdNodes:
    def test_empty_cmd_nodes_returns_exp_nodes(self):
        from app.services.nodes_service import _check_cmd_nodes

        exp = ["m3-1.grenoble.iot-lab.info", "m3-2.grenoble.iot-lab.info"]
        assert _check_cmd_nodes([], exp, 1, "alice") == exp

    def test_valid_subset_returned(self):
        from app.services.nodes_service import _check_cmd_nodes

        exp = ["m3-1.grenoble.iot-lab.info", "m3-2.grenoble.iot-lab.info"]
        result = _check_cmd_nodes(["m3-1.grenoble.iot-lab.info"], exp, 1, "alice")
        assert result == ["m3-1.grenoble.iot-lab.info"]

    def test_invalid_nodes_raise_value_error(self):
        from app.services.nodes_service import _check_cmd_nodes

        with pytest.raises(ValueError, match="not part of experiment"):
            _check_cmd_nodes(
                ["m3-99.grenoble.iot-lab.info"],
                ["m3-1.grenoble.iot-lab.info"],
                42,
                "alice",
            )


class TestNodesServiceSendCmdNodes:
    async def test_dispatches_command(self, oar_client, nodes_settings):
        oar_client.get_job_details.return_value = _make_job()
        svc = _make_nodes_service(oar_client, nodes_settings)
        with patch(
            "app.services.nodes_service._dispatch_post", new_callable=AsyncMock
        ) as mock_post:
            mock_post.return_value = {"0": {"m3-1.grenoble.iot-lab.info": ""}}
            result = await svc.send_cmd_nodes(1, "alice", "start", [])
        mock_post.assert_awaited_once()
        assert result == {"0": ["m3-1.grenoble.iot-lab.info"]}

    async def test_wrong_user_raises_permission_error(self, oar_client, nodes_settings):
        oar_client.get_job_details.return_value = _make_job(user="bob")
        svc = _make_nodes_service(oar_client, nodes_settings)
        with pytest.raises(PermissionError, match="not authorized"):
            await svc.send_cmd_nodes(1, "alice", "start", [])

    async def test_non_running_state_raises_value_error(
        self, oar_client, nodes_settings
    ):
        oar_client.get_job_details.return_value = _make_job(state="Terminated")
        svc = _make_nodes_service(oar_client, nodes_settings)
        with pytest.raises(ValueError, match="not allowed"):
            await svc.send_cmd_nodes(1, "alice", "start", [])

    async def test_invalid_nodes_raises_value_error(self, oar_client, nodes_settings):
        oar_client.get_job_details.return_value = _make_job()
        svc = _make_nodes_service(oar_client, nodes_settings)
        with pytest.raises(ValueError, match="not part of experiment"):
            await svc.send_cmd_nodes(
                1, "alice", "start", ["m3-99.grenoble.iot-lab.info"]
            )


class TestNodesServiceSendCmdUpdateNodes:
    async def test_dispatches_firmware(self, oar_client, nodes_settings):
        oar_client.get_job_details.return_value = _make_job()
        svc = _make_nodes_service(oar_client, nodes_settings)
        with patch(
            "app.services.nodes_service._dispatch_multipart", new_callable=AsyncMock
        ) as mock_mp:
            mock_mp.return_value = {"0": {"m3-1.grenoble.iot-lab.info": ""}}
            result = await svc.send_cmd_update_nodes(
                1, "alice", "fw.elf", b"\x7fELF" + b"\x00" * 64, []
            )
        mock_mp.assert_awaited_once()
        site_files = mock_mp.call_args[0][2]
        assert site_files["grenoble"][0][0] == "fw.elf"
        assert result == {"0": ["m3-1.grenoble.iot-lab.info"]}

    async def test_wrong_user_raises_permission_error(self, oar_client, nodes_settings):
        oar_client.get_job_details.return_value = _make_job(user="bob")
        svc = _make_nodes_service(oar_client, nodes_settings)
        with pytest.raises(PermissionError, match="not authorized"):
            await svc.send_cmd_update_nodes(1, "alice", "fw.elf", b"\x7fELF", [])

    async def test_non_running_state_raises_value_error(
        self, oar_client, nodes_settings
    ):
        oar_client.get_job_details.return_value = _make_job(state="Error")
        svc = _make_nodes_service(oar_client, nodes_settings)
        with pytest.raises(ValueError, match="not allowed"):
            await svc.send_cmd_update_nodes(1, "alice", "fw.elf", b"\x7fELF", [])

    async def test_invalid_nodes_raises_value_error(self, oar_client, nodes_settings):
        oar_client.get_job_details.return_value = _make_job()
        svc = _make_nodes_service(oar_client, nodes_settings)
        with pytest.raises(ValueError, match="not part of experiment"):
            await svc.send_cmd_update_nodes(
                1, "alice", "fw.elf", b"\x7fELF", ["m3-99.grenoble.iot-lab.info"]
            )


class TestNodesServiceSendCmdUpdateBinaryNodes:
    async def test_dispatches_binary_firmware(self, oar_client, nodes_settings):
        from app.schemas.experiment import FlashBinaryFirmware

        oar_client.get_job_details.return_value = _make_job(
            nodes=["m3-1.grenoble.iot-lab.info"]
        )
        svc = _make_nodes_service(oar_client, nodes_settings)
        flash = FlashBinaryFirmware(nodes=["m3-1.grenoble.iot-lab.info"], offset=0)
        with patch(
            "app.services.nodes_service._dispatch_multipart", new_callable=AsyncMock
        ) as mock_mp:
            mock_mp.return_value = {"0": {"m3-1.grenoble.iot-lab.info": ""}}
            result = await svc.send_cmd_update_binary_nodes(
                1, "alice", "app.bin", b"\x7fELF" + b"\x00" * 64, flash
            )
        mock_mp.assert_awaited_once()
        path_arg = mock_mp.call_args[0][1]
        assert "binary=true" in path_arg
        assert "offset=0" in path_arg
        site_files = mock_mp.call_args[0][2]
        assert [name for name, _, _ in site_files["grenoble"]] == [
            "app.bin",
            "nodes.json",
        ]
        assert result == {"0": ["m3-1.grenoble.iot-lab.info"]}

    async def test_wrong_user_raises_permission_error(self, oar_client, nodes_settings):
        from app.schemas.experiment import FlashBinaryFirmware

        oar_client.get_job_details.return_value = _make_job(user="bob")
        svc = _make_nodes_service(oar_client, nodes_settings)
        flash = FlashBinaryFirmware(nodes=["m3-1.grenoble.iot-lab.info"])
        with pytest.raises(PermissionError, match="not authorized"):
            await svc.send_cmd_update_binary_nodes(
                1, "alice", "fw.bin", b"\x7fELF", flash
            )

    async def test_non_running_state_raises_value_error(
        self, oar_client, nodes_settings
    ):
        from app.schemas.experiment import FlashBinaryFirmware

        oar_client.get_job_details.return_value = _make_job(state="Waiting")
        svc = _make_nodes_service(oar_client, nodes_settings)
        flash = FlashBinaryFirmware(nodes=["m3-1.grenoble.iot-lab.info"])
        with pytest.raises(ValueError, match="not allowed"):
            await svc.send_cmd_update_binary_nodes(
                1, "alice", "fw.bin", b"\x7fELF", flash
            )

    async def test_invalid_nodes_raises_value_error(self, oar_client, nodes_settings):
        from app.schemas.experiment import FlashBinaryFirmware

        oar_client.get_job_details.return_value = _make_job(
            nodes=["m3-1.grenoble.iot-lab.info"]
        )
        svc = _make_nodes_service(oar_client, nodes_settings)
        flash = FlashBinaryFirmware(nodes=["m3-99.grenoble.iot-lab.info"])
        with pytest.raises(ValueError, match="not part of experiment"):
            await svc.send_cmd_update_binary_nodes(
                1, "alice", "fw.bin", b"\x7fELF", flash
            )


class TestNodesServiceSendFirmwareUpdateNodes:
    async def test_dispatches_named_firmware(
        self, oar_client, nodes_settings, tmp_path
    ):
        from app.schemas.firmware import Firmware
        from app.services.firmware_service import FirmwareService

        oar_client.get_job_details.return_value = _make_job()
        FirmwareService(nodes_settings).save_user_firmware(
            "alice",
            Firmware(name="fw1", filename="fw1.elf", archi="m3"),
            b"\x7fELF" + b"\x00" * 64,
        )
        svc = _make_nodes_service(oar_client, nodes_settings)
        with patch(
            "app.services.nodes_service._dispatch_multipart", new_callable=AsyncMock
        ) as mock_mp:
            mock_mp.return_value = {"0": {"m3-1.grenoble.iot-lab.info": ""}}
            result = await svc.send_firmware_update_nodes(1, "alice", "fw1", [])
        mock_mp.assert_awaited_once()
        site_files = mock_mp.call_args[0][2]
        assert site_files["grenoble"][0][0] == "fw1.elf"
        assert result == {"0": ["m3-1.grenoble.iot-lab.info"]}

    async def test_wrong_user_raises_permission_error(self, oar_client, nodes_settings):
        oar_client.get_job_details.return_value = _make_job(user="bob")
        svc = _make_nodes_service(oar_client, nodes_settings)
        with pytest.raises(PermissionError, match="not authorized"):
            await svc.send_firmware_update_nodes(1, "alice", "fw1", [])

    async def test_non_running_state_raises_value_error(
        self, oar_client, nodes_settings
    ):
        oar_client.get_job_details.return_value = _make_job(state="Terminated")
        svc = _make_nodes_service(oar_client, nodes_settings)
        with pytest.raises(ValueError, match="not allowed"):
            await svc.send_firmware_update_nodes(1, "alice", "fw1", [])

    async def test_invalid_nodes_raises_value_error(self, oar_client, nodes_settings):
        oar_client.get_job_details.return_value = _make_job()
        svc = _make_nodes_service(oar_client, nodes_settings)
        with pytest.raises(ValueError, match="not part of experiment"):
            await svc.send_firmware_update_nodes(
                1, "alice", "fw1", ["m3-99.grenoble.iot-lab.info"]
            )


class TestNodesServiceSendCmdProfileNodes:
    async def test_dispatches_profile(self, oar_client, nodes_settings):
        from app.schemas.profile import M3Consumption, M3Profile
        from app.services.profiles_service import ProfilesService

        oar_client.get_job_details.return_value = _make_job()
        ProfilesService(nodes_settings).save_profile(
            M3Profile(
                profilename="p1",
                nodearch="m3",
                consumption=M3Consumption(
                    current=True, voltage=True, power=True, period=8244, average=1
                ),
            ),
            "alice",
        )
        svc = _make_nodes_service(oar_client, nodes_settings)
        with patch(
            "app.services.nodes_service._dispatch_post", new_callable=AsyncMock
        ) as mock_post:
            mock_post.return_value = {"0": {"m3-1.grenoble.iot-lab.info": ""}}
            result = await svc.send_cmd_profile_nodes(1, "alice", "p1", [])
        mock_post.assert_awaited_once()
        assert result == {"0": ["m3-1.grenoble.iot-lab.info"]}

    async def test_wrong_user_raises_permission_error(self, oar_client, nodes_settings):
        oar_client.get_job_details.return_value = _make_job(user="bob")
        svc = _make_nodes_service(oar_client, nodes_settings)
        with pytest.raises(PermissionError, match="not authorized"):
            await svc.send_cmd_profile_nodes(1, "alice", "p1", [])

    async def test_non_running_state_raises_value_error(
        self, oar_client, nodes_settings
    ):
        oar_client.get_job_details.return_value = _make_job(state="Waiting")
        svc = _make_nodes_service(oar_client, nodes_settings)
        with pytest.raises(ValueError, match="not allowed"):
            await svc.send_cmd_profile_nodes(1, "alice", "p1", [])

    async def test_invalid_nodes_raises_value_error(self, oar_client, nodes_settings):
        oar_client.get_job_details.return_value = _make_job()
        svc = _make_nodes_service(oar_client, nodes_settings)
        with pytest.raises(ValueError, match="not part of experiment"):
            await svc.send_cmd_profile_nodes(
                1, "alice", "p1", ["m3-99.grenoble.iot-lab.info"]
            )


class TestNodesServiceSendLoadProfileNodes:
    async def test_dispatches_inline_profile(self, oar_client, nodes_settings):
        from app.schemas.profile import M3Consumption, M3Profile

        oar_client.get_job_details.return_value = _make_job()
        profile_json = (
            M3Profile(
                profilename="p1",
                nodearch="m3",
                consumption=M3Consumption(
                    current=True, voltage=True, power=True, period=8244, average=1
                ),
            )
            .model_dump_json(exclude_none=True)
            .encode()
        )
        svc = _make_nodes_service(oar_client, nodes_settings)
        with patch(
            "app.services.nodes_service._dispatch_post", new_callable=AsyncMock
        ) as mock_post:
            mock_post.return_value = {"0": {"m3-1.grenoble.iot-lab.info": ""}}
            result = await svc.send_load_profile_nodes(1, "alice", profile_json, [])
        mock_post.assert_awaited_once()
        assert result == {"0": ["m3-1.grenoble.iot-lab.info"]}

    async def test_wrong_user_raises_permission_error(self, oar_client, nodes_settings):
        from app.schemas.profile import M3Consumption, M3Profile

        oar_client.get_job_details.return_value = _make_job(user="bob")
        profile_json = (
            M3Profile(
                profilename="p1",
                nodearch="m3",
                consumption=M3Consumption(
                    current=True, voltage=True, power=True, period=8244, average=1
                ),
            )
            .model_dump_json(exclude_none=True)
            .encode()
        )
        svc = _make_nodes_service(oar_client, nodes_settings)
        with pytest.raises(PermissionError, match="not authorized"):
            await svc.send_load_profile_nodes(1, "alice", profile_json, [])

    async def test_non_running_state_raises_value_error(
        self, oar_client, nodes_settings
    ):
        from app.schemas.profile import M3Consumption, M3Profile

        oar_client.get_job_details.return_value = _make_job(state="Terminated")
        profile_json = (
            M3Profile(
                profilename="p1",
                nodearch="m3",
                consumption=M3Consumption(
                    current=True, voltage=True, power=True, period=8244, average=1
                ),
            )
            .model_dump_json(exclude_none=True)
            .encode()
        )
        svc = _make_nodes_service(oar_client, nodes_settings)
        with pytest.raises(ValueError, match="not allowed"):
            await svc.send_load_profile_nodes(1, "alice", profile_json, [])

    async def test_invalid_profile_json_raises(self, oar_client, nodes_settings):
        oar_client.get_job_details.return_value = _make_job()
        svc = _make_nodes_service(oar_client, nodes_settings)
        with pytest.raises(Exception):
            await svc.send_load_profile_nodes(1, "alice", b"not-json", [])


class TestNodesServiceSendUpdateNodesProperties:
    async def test_dispatches_put_to_all_sites(self, oar_client, nodes_settings):
        svc = _make_nodes_service(oar_client, nodes_settings)
        with patch(
            "app.services.experiment_service._dispatch_put", new_callable=AsyncMock
        ) as mock_put:
            await svc.send_update_nodes_properties()
        mock_put.assert_awaited_once()
        _, path_arg, sites_arg = mock_put.call_args[0]
        assert path_arg == "nodes"
        assert "grenoble" in sites_arg
        # The cached testbed inventory is reloaded as part of the update.
        oar_client.refresh_resources_properties.assert_awaited_once()
