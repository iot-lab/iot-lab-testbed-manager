# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Node command dispatch to site managers."""

import json
import logging
import tempfile
from pathlib import Path

from app.clients.oar_client import OarClient
from app.core.config import Settings
from app.schemas.experiment import FlashBinaryFirmware
from app.services.experiment_service import (
    _dispatch_multipart,
    _dispatch_post,
    _log_nodes_result,
)
from app.services.firmware_service import FirmwareService
from app.services.profiles_service import ProfilesService
from app.utils.firmware import check_firmware_size, decode_base64_if_needed
from app.utils.nodes import (
    nodes_by_result,
    nodes_by_site,
    nodes_update_request_by_site,
)

logger = logging.getLogger(__name__)


def _check_cmd_nodes(
    cmd_nodes: list[str], exp_nodes: list[str], exp_id: int, user_login: str
) -> list[str]:
    exp_set = set(exp_nodes)
    if not cmd_nodes:
        return exp_nodes
    invalid = [n for n in cmd_nodes if n not in exp_set]
    if invalid:
        raise ValueError(f"Nodes {invalid} are not part of experiment {exp_id}")
    return cmd_nodes


def _check_profile_cmd_nodes(
    cmd_nodes: list[str], exp_nodes: list[str], exp_id: int
) -> list[str]:
    return _check_cmd_nodes(cmd_nodes, exp_nodes, exp_id, "")


class NodesService:
    def __init__(
        self,
        oar_client: OarClient,
        settings: Settings,
    ):
        self._oar = oar_client
        self._settings = settings
        self._profiles = ProfilesService(settings)
        self._firmwares = FirmwareService(settings)

    def _site_map(self) -> dict[str, str]:
        return self._settings.site_manager_map

    async def send_cmd_nodes(
        self,
        exp_id: int,
        user_login: str,
        command: str,
        cmd_nodes: list[str],
    ) -> dict[str, list[str]]:
        job = await self._oar.get_job_details(exp_id, user_login)
        if user_login != job.user:
            raise PermissionError(f"User `{user_login}` is not authorized.")
        if job.state != "Running":
            raise ValueError(f"Experiment state is not allowed: {job.state}")
        nodes = _check_cmd_nodes(cmd_nodes, list(job.nodes or []), exp_id, user_login)
        bodies = {site: json.dumps(ns) for site, ns in nodes_by_site(nodes).items()}
        ret = await _dispatch_post(self._site_map(), f"nodes?{command}", bodies)
        _log_nodes_result(f"Experiment {exp_id} ({user_login}) {command}", ret)
        return nodes_by_result(ret)

    async def _dispatch_update_nodes(
        self,
        nodes: list[str],
        fw_name: str,
        fw_content: bytes,
        binary: bool = False,
        offset: int = 0,
    ) -> dict[str, dict[str, str]]:
        """Send a firmware to the site managers of `nodes`.

        The firmware keeps its original name (the Java service saved it as
        firmware--<name>): the site managers forward it to the gateways,
        whose flashers may rely on the file extension.
        """
        import shutil

        tmp_dir = Path(tempfile.mkdtemp())
        try:
            fw_file = tmp_dir / "firmware.bin"
            fw_file.write_bytes(fw_content)
            decode_base64_if_needed(fw_file)
            decoded = fw_file.read_bytes()
            check_firmware_size(decoded, self._settings.firmware_max_size_mb)

            site_files: dict[str, list[tuple[str, bytes, str]]] = {}
            for site, ns in nodes_by_site(nodes).items():
                files = [
                    (fw_name, decoded, "application/octet-stream"),
                    ("nodes.json", json.dumps(ns).encode(), "application/json"),
                ]
                site_files[site] = files

            path = f"nodes?update&binary={str(binary).lower()}&offset={offset}"
            return await _dispatch_multipart(self._site_map(), path, site_files)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    async def send_cmd_update_nodes(
        self,
        exp_id: int,
        user_login: str,
        fw_name: str,
        fw_content: bytes,
        cmd_nodes: list[str],
    ) -> dict[str, list[str]]:
        job = await self._oar.get_job_details(exp_id, user_login)
        if user_login != job.user:
            raise PermissionError(f"User `{user_login}` is not authorized.")
        if job.state != "Running":
            raise ValueError(f"Experiment state is not allowed: {job.state}")
        nodes = _check_cmd_nodes(cmd_nodes, list(job.nodes or []), exp_id, user_login)
        ret = await self._dispatch_update_nodes(nodes, fw_name, fw_content)
        _log_nodes_result(f"Experiment {exp_id} ({user_login}) flash {fw_name}", ret)
        return nodes_by_result(ret)

    async def send_cmd_update_binary_nodes(
        self,
        exp_id: int,
        user_login: str,
        fw_name: str,
        fw_content: bytes,
        flash_firmware: FlashBinaryFirmware,
    ) -> dict[str, list[str]]:
        job = await self._oar.get_job_details(exp_id, user_login)
        if user_login != job.user:
            raise PermissionError(f"User `{user_login}` is not authorized.")
        if job.state != "Running":
            raise ValueError(f"Experiment state is not allowed: {job.state}")
        nodes = _check_cmd_nodes(
            list(flash_firmware.nodes), list(job.nodes or []), exp_id, user_login
        )
        ret = await self._dispatch_update_nodes(
            nodes, fw_name, fw_content, binary=True, offset=flash_firmware.offset
        )
        _log_nodes_result(
            f"Experiment {exp_id} ({user_login}) flash binary {fw_name} "
            f"at {flash_firmware.offset}",
            ret,
        )
        return nodes_by_result(ret)

    async def send_firmware_update_nodes(
        self,
        exp_id: int,
        user_login: str,
        firmware_name: str,
        cmd_nodes: list[str],
    ) -> dict[str, list[str]]:
        job = await self._oar.get_job_details(exp_id, user_login)
        if user_login != job.user:
            raise PermissionError(f"User `{user_login}` is not authorized.")
        if job.state != "Running":
            raise ValueError(f"Experiment state is not allowed: {job.state}")
        nodes = _check_cmd_nodes(cmd_nodes, list(job.nodes or []), exp_id, user_login)
        fw_file = self._firmwares.get_firmware_file(user_login, firmware_name)
        ret = await self._dispatch_update_nodes(
            nodes, fw_file.name, fw_file.read_bytes()
        )
        _log_nodes_result(
            f"Experiment {exp_id} ({user_login}) flash {fw_file.name}", ret
        )
        return nodes_by_result(ret)

    async def send_cmd_profile_nodes(
        self,
        exp_id: int,
        user_login: str,
        profile_name: str,
        cmd_nodes: list[str],
    ) -> dict[str, list[str]]:
        job = await self._oar.get_job_details(exp_id, user_login)
        if user_login != job.user:
            raise PermissionError(f"User `{user_login}` is not authorized.")
        if job.state != "Running":
            raise ValueError(f"Experiment state is not allowed: {job.state}")
        nodes = _check_profile_cmd_nodes(cmd_nodes, list(job.nodes or []), exp_id)
        profile = self._profiles.get_profile(profile_name, user_login)
        profile_json = profile.model_dump_json(exclude_none=True)
        bodies = nodes_update_request_by_site(nodes, profile_json)
        ret = await _dispatch_post(self._site_map(), "nodes?profile", bodies)
        _log_nodes_result(
            f"Experiment {exp_id} ({user_login}) profile {profile_name}", ret
        )
        return nodes_by_result(ret)

    async def send_load_profile_nodes(
        self,
        exp_id: int,
        user_login: str,
        profile_json: bytes,
        cmd_nodes: list[str],
    ) -> dict[str, list[str]]:
        from pydantic import TypeAdapter

        from app.schemas.profile import Profile

        _adapter: TypeAdapter = TypeAdapter(Profile)  # type: ignore[type-arg]
        job = await self._oar.get_job_details(exp_id, user_login)
        if user_login != job.user:
            raise PermissionError(f"User `{user_login}` is not authorized.")
        if job.state != "Running":
            raise ValueError(f"Experiment state is not allowed: {job.state}")
        _adapter.validate_json(profile_json)  # type: ignore[call-arg]
        nodes = _check_profile_cmd_nodes(cmd_nodes, list(job.nodes or []), exp_id)
        bodies = nodes_update_request_by_site(nodes, profile_json.decode())
        ret = await _dispatch_post(self._site_map(), "nodes?profile", bodies)
        _log_nodes_result(f"Experiment {exp_id} ({user_login}) load profile", ret)
        return nodes_by_result(ret)

    async def send_update_nodes_properties(self) -> None:
        from app.services.experiment_service import _dispatch_put

        # Reload the cached testbed inventory, then notify the site managers
        # (mirrors the original NodesResource.updateNodes behavior).
        await self._oar.refresh_resources_properties()
        sites = set(self._settings.site_manager_map.keys())
        ret = await _dispatch_put(self._site_map(), "nodes", sites)
        logger.info("Nodes properties reloaded on site managers: %s", ret)
