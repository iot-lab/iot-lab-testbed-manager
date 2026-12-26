# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Experiments router — submit, list, control, node commands, scripts."""

import json
import logging

from fastapi import APIRouter, Body, Depends, HTTPException, Request, status
from fastapi.responses import FileResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.clients.ldap_client import LdapClient
from app.clients.oar_client import AdmissionRefused
from app.core.deps import (
    get_destinations_service,
    get_experiment_service,
    get_experiments_service,
    get_ldap_client,
    get_nodes_service,
)
from app.core.errors import error_detail
from app.core.forms import read_form
from app.core.security import (
    get_admin_user,
    is_current_user_admin,
    require_scopes,
    require_streaming_proxy,
)
from app.schemas.experiment import StreamingAccess
from app.schemas.user import User
from app.services.destinations_service import DestinationsService
from app.services.experiment_service import ExperimentService
from app.services.experiments_service import ExperimentsService
from app.services.nodes_service import NodesService
from app.utils.nodes import get_node_id

router = APIRouter(prefix="/experiments", tags=["experiments"])
logger = logging.getLogger(__name__)

# Open node commands a user may send on an experiment (see the Java
# ExperimentsResource COMMAND list). Anything else, in particular the
# control node commands of the site managers, is rejected here instead of
# being forwarded blindly.
_NODE_COMMANDS = {
    "start",
    "stop",
    "reset",
    "debug-start",
    "debug-stop",
    "update-idle",
    "profile-reset",
    "flash-idle",
}
# Old request format still sent by some clients
_NODE_COMMAND_ALIASES = {"flash-idle": "update-idle"}


def _err(exc: Exception) -> HTTPException:
    if isinstance(exc, StarletteHTTPException):
        return exc
    if isinstance(exc, (PermissionError, AdmissionRefused)):
        return HTTPException(status.HTTP_403_FORBIDDEN, detail=error_detail(exc))
    if isinstance(exc, (ValueError, IndexError)):
        return HTTPException(status.HTTP_400_BAD_REQUEST, detail=error_detail(exc))
    if isinstance(exc, FileNotFoundError):
        return HTTPException(status.HTTP_404_NOT_FOUND, detail=error_detail(exc))
    return HTTPException(
        status.HTTP_500_INTERNAL_SERVER_ERROR, detail=error_detail(exc)
    )


def _map_state(state: str) -> str:
    """OAR stores a user-stopped job as Error; map the public Stopped filter."""
    if "Stopped" in state and "Error" not in state:
        return state + ",Error"
    return state


def _body_list(body: dict | list | None, key: str) -> list[str]:
    """Return the list carried by a node or site command body.

    The Java API read a bare JSON array (what the CLI tools still send);
    the webportal wraps it as {"<key>": [...]}. Both are accepted.
    """
    if body is None:
        return []
    if isinstance(body, list):
        return [str(item) for item in body]
    return [str(item) for item in body.get(key) or []]


async def _parse_multipart(request: Request) -> dict[str, bytes]:
    """Return field_name → raw bytes for all multipart/form parts."""
    form = await read_form(request)
    result: dict[str, bytes] = {}
    for name, field in form.items():
        if hasattr(field, "read"):
            result[name] = await field.read()
        else:
            result[name] = str(field).encode()
    return result


def _pop_json_part(parts: dict[str, bytes], accept) -> bytes | None:
    """Remove and return the first part whose content is JSON accepted by `accept`.

    Node commands identify their JSON part by content, not by field name: the
    Java service did the same, and the clients use different names (the
    webportal sends experiment<id>.json, the CLI nodes.json or experiment.json).
    """
    for name, content in list(parts.items()):
        try:
            data = json.loads(content)
        except (ValueError, UnicodeDecodeError):
            continue
        if accept(data):
            del parts[name]
            return content
    return None


# ─── list endpoints (static paths before /{id}) ───────────────────────────────


@router.get("/running")
async def get_running_experiments(
    limit: str = "500",
    offset: str = "0",
    service: ExperimentsService = Depends(get_experiments_service),
):
    if int(limit) > 500:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, detail="Limit value is out of range"
        )
    try:
        jobs = await service.get_running_experiments(limit, offset)
        return {"items": [j.model_dump(exclude_none=True) for j in jobs]}
    except Exception as exc:
        raise _err(exc)


@router.get("/total/all")
async def get_experiments_all_total(
    admin_user: User = Depends(get_admin_user),
    service: ExperimentsService = Depends(get_experiments_service),
):
    try:
        return await service.get_experiments_total()
    except Exception as exc:
        raise _err(exc)


@router.get("/total/users/{user}")
async def get_experiments_user_total(
    user: str,
    admin_user: User = Depends(get_admin_user),
    service: ExperimentsService = Depends(get_experiments_service),
):
    try:
        return await service.get_experiments_total_user(user)
    except Exception as exc:
        raise _err(exc)


@router.get("/total")
async def get_experiments_total(
    current_user: User = Depends(require_scopes("read")),
    service: ExperimentsService = Depends(get_experiments_service),
):
    try:
        return await service.get_experiments_total_user(current_user.login or "")
    except Exception as exc:
        raise _err(exc)


@router.get("/all")
async def get_all_experiments(
    state: str = "Running,Terminated,Error,Waiting",
    limit: str = "500",
    offset: str = "0",
    admin_user: User = Depends(get_admin_user),
    service: ExperimentsService = Depends(get_experiments_service),
):
    if int(limit) > 500:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, detail="Limit value is out of range"
        )
    try:
        jobs = await service.get_experiments(
            _map_state(state), limit, offset, include_nodes=False
        )
        return {"items": [j.model_dump(exclude_none=True) for j in jobs]}
    except Exception as exc:
        raise _err(exc)


@router.get("/users/{user}")
async def get_user_experiments(
    user: str,
    state: str = "Running,Terminated,Error,Waiting",
    limit: str = "500",
    offset: str = "0",
    admin_user: User = Depends(get_admin_user),
    service: ExperimentsService = Depends(get_experiments_service),
):
    try:
        jobs = await service.get_user_experiments(
            user, _map_state(state), limit, offset
        )
        return {"items": [j.model_dump(exclude_none=True) for j in jobs]}
    except Exception as exc:
        raise _err(exc)


@router.get("")
async def get_experiments(
    state: str = "Running,Terminated,Error,Waiting",
    limit: str = "500",
    offset: str = "0",
    current_user: User = Depends(require_scopes("read")),
    service: ExperimentsService = Depends(get_experiments_service),
):
    try:
        jobs = await service.get_user_experiments(
            current_user.login or "", _map_state(state), limit, offset
        )
        return {"items": [j.model_dump(exclude_none=True) for j in jobs]}
    except Exception as exc:
        raise _err(exc)


# ─── single experiment ─────────────────────────────────────────────────────────


@router.get("/{id}/token")
async def get_experiment_wstoken(
    id: int,
    current_user: User = Depends(require_scopes("experiments")),
    admin: bool = Depends(is_current_user_admin),
    service: ExperimentService = Depends(get_experiment_service),
):
    try:
        return await service.get_experiment_wstoken(id, current_user.login or "", admin)
    except Exception as exc:
        raise _err(exc)


@router.get(
    "/{id}/streaming",
    response_model=StreamingAccess,
    dependencies=[Depends(require_streaming_proxy)],
)
async def get_experiment_streaming_access(
    id: int,
    service: ExperimentService = Depends(get_experiment_service),
    ldap_client: LdapClient = Depends(get_ldap_client),
    destinations: DestinationsService = Depends(get_destinations_service),
):
    """Experiment token, owner, tenant and destinations of the owner, for
    the streaming proxy of the measures (streaming admin token)"""
    try:
        token, owner = await service.get_experiment_streaming_token(id)
        return StreamingAccess(
            token=token,
            owner=owner,
            account_id=ldap_client.get_uid_number(owner),
            destinations=destinations.get_destinations_access(owner),
        )
    except Exception as exc:
        raise _err(exc)


@router.get("/{id}/data")
async def get_experiment_archive(
    id: int,
    current_user: User = Depends(require_scopes("experiments")),
    service: ExperimentService = Depends(get_experiment_service),
):
    try:
        archive = await service.get_experiment_archive(id, current_user.login or "")
        return FileResponse(
            str(archive), media_type="application/gzip", filename=archive.name
        )
    except Exception as exc:
        raise _err(exc)


@router.get("/{id}/deployment")
async def get_experiment_deployment(
    id: int,
    current_user: User = Depends(require_scopes("read")),
    admin: bool = Depends(is_current_user_admin),
    service: ExperimentService = Depends(get_experiment_service),
):
    try:
        return await service.get_experiment_deployment(
            id, current_user.login or "", admin
        )
    except Exception as exc:
        raise _err(exc)


@router.get("/{id}/nodes_ids")
async def get_experiment_nodes_ids(
    id: int,
    current_user: User = Depends(require_scopes("read")),
    service: ExperimentService = Depends(get_experiment_service),
):
    from app.schemas.nodes import _node_ids_to_range_string

    try:
        nodes_props = await service.get_experiment_nodes(
            id, current_user.login or "", False
        )
        # Group node ids by site then archi, then encode each group as a compact
        # range string, e.g. {"grenoble": {"m3": "1-3+7"}} (matches Java output).
        site_archi_ids: dict[str, dict[str, list[int]]] = {}
        for props in nodes_props:
            site = props.get("site", "")
            archi = (props.get("archi") or "").split(":")[0]
            # the number of the node name (m3-1): the uid is a hardware id
            node_id = get_node_id(props.get("network_address") or "")
            site_archi_ids.setdefault(site, {}).setdefault(archi, []).append(node_id)
        items = [
            {
                site: {
                    archi: _node_ids_to_range_string(sorted(ids))
                    for archi, ids in archis.items()
                }
            }
            for site, archis in site_archi_ids.items()
        ]
        return {"items": items}
    except Exception as exc:
        raise _err(exc)


@router.get("/{id}/nodes")
async def get_experiment_nodes(
    id: int,
    current_user: User = Depends(require_scopes("read")),
    admin: bool = Depends(is_current_user_admin),
    service: ExperimentService = Depends(get_experiment_service),
):
    try:
        nodes = await service.get_experiment_nodes(id, current_user.login or "", admin)
        return {"items": nodes}
    except Exception as exc:
        raise _err(exc)


@router.get("/{id}")
async def get_experiment(
    id: int,
    current_user: User = Depends(require_scopes("read")),
    admin: bool = Depends(is_current_user_admin),
    service: ExperimentService = Depends(get_experiment_service),
):
    try:
        return await service.get_experiment(id, current_user.login or "", admin)
    except Exception as exc:
        raise _err(exc)


# ─── submit / stop ─────────────────────────────────────────────────────────────


async def _parse_exp_multipart(
    request: Request,
) -> tuple[bytes, dict[str, bytes], dict[str, bytes]]:
    """Parse experiment submission multipart into (exp_json, fw_files, script_files)."""
    parts = await _parse_multipart(request)
    # The webportal names the description experiment.json, the CLI
    # new_exp.json; the Java service found it by content. Known names first,
    # then any part holding a JSON object.
    exp_json = parts.pop("experiment.json", None) or parts.pop("experiment", None)
    if exp_json is None:
        exp_json = _pop_json_part(parts, lambda d: isinstance(d, dict))
    if exp_json is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, detail="Missing experiment.json"
        )

    script_names: set[str] = set()
    try:
        data = json.loads(exp_json)
        sa = data.get("siteassociations") or {}
        for s in sa.get("script") or []:
            if s.get("scriptname"):
                script_names.add(s["scriptname"])
        for s in sa.get("scriptconfig") or []:
            if s.get("scriptconfigname"):
                script_names.add(s["scriptconfigname"])
    except (json.JSONDecodeError, AttributeError):
        pass

    firmware_files: dict[str, bytes] = {}
    script_files: dict[str, bytes] = {}
    for name, content in parts.items():
        if name in script_names:
            script_files[name] = content
        else:
            firmware_files[name] = content
    return exp_json, firmware_files, script_files


@router.post("")
async def submit_experiment(
    request: Request,
    current_user: User = Depends(require_scopes("experiments")),
    service: ExperimentService = Depends(get_experiment_service),
):
    try:
        exp_json, fw_files, script_files = await _parse_exp_multipart(request)
        return await service.submit_experiment(
            exp_json, fw_files, script_files, current_user.login or ""
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise _err(exc)


@router.post("/{user}")
async def submit_experiment_as_user(
    user: str,
    request: Request,
    admin_user: User = Depends(get_admin_user),
    service: ExperimentService = Depends(get_experiment_service),
):
    try:
        exp_json, fw_files, script_files = await _parse_exp_multipart(request)
        return await service.submit_experiment(exp_json, fw_files, script_files, user)
    except HTTPException:
        raise
    except Exception as exc:
        raise _err(exc)


@router.delete("/{id}")
async def stop_experiment(
    id: int,
    current_user: User = Depends(require_scopes("experiments")),
    admin: bool = Depends(is_current_user_admin),
    service: ExperimentService = Depends(get_experiment_service),
):
    try:
        return await service.stop_experiment(id, current_user.login or "", admin)
    except Exception as exc:
        raise _err(exc)


@router.post("/{id}/reload")
async def reload_experiment(
    id: int,
    scheduled: dict = Body(default_factory=dict),
    current_user: User = Depends(require_scopes("experiments")),
    service: ExperimentService = Depends(get_experiment_service),
):
    try:
        return await service.reload_experiment(id, current_user.login or "", scheduled)
    except Exception as exc:
        raise _err(exc)


# ─── scripts ───────────────────────────────────────────────────────────────────


@router.post("/{id}/scripts/run")
async def run_experiment_scripts(
    id: int,
    request: Request,
    current_user: User = Depends(require_scopes("experiments")),
    service: ExperimentService = Depends(get_experiment_service),
):
    try:
        parts = await _parse_multipart(request)
        # siteassoc.json from the Java-era clients, script.json from
        # iotlab-experiment; otherwise the part holding the associations object
        site_assoc_json = parts.pop("siteassoc.json", None) or parts.pop(
            "script.json", None
        )
        if site_assoc_json is None:
            site_assoc_json = _pop_json_part(
                parts,
                lambda d: (
                    isinstance(d, dict) and ("script" in d or "scriptconfig" in d)
                ),
            )
        if site_assoc_json is None:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, detail="Missing siteassoc.json"
            )
        return await service.run_experiment_scripts(
            id, site_assoc_json, parts, current_user.login or ""
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise _err(exc)


@router.post("/{id}/scripts/kill")
async def kill_experiment_scripts(
    id: int,
    body: dict | list | None = Body(default=None),
    current_user: User = Depends(require_scopes("experiments")),
    service: ExperimentService = Depends(get_experiment_service),
):
    try:
        return await service.kill_experiment_scripts(
            id, _body_list(body, "sites"), current_user.login or ""
        )
    except Exception as exc:
        raise _err(exc)


@router.post("/{id}/scripts/status")
async def get_experiment_scripts_status(
    id: int,
    body: dict | list | None = Body(default=None),
    current_user: User = Depends(require_scopes("experiments")),
    service: ExperimentService = Depends(get_experiment_service),
):
    try:
        return await service.get_experiment_scripts_status(
            id, _body_list(body, "sites"), current_user.login or ""
        )
    except Exception as exc:
        raise _err(exc)


# ─── node commands — specific paths before /{cmd} catch-all ───────────────────


@router.post("/{id}/nodes/flash/binary")
async def send_cmd_update_nodes_binary(
    id: int,
    request: Request,
    current_user: User = Depends(require_scopes("experiments")),
    service: NodesService = Depends(get_nodes_service),
):
    from app.schemas.experiment import FlashBinaryFirmware

    try:
        parts = await _parse_multipart(request)
        # {"nodes": [...], "offset": n}; absent = all nodes, offset 0 (as Java)
        flash_json = _pop_json_part(parts, lambda d: isinstance(d, dict))
        if not parts:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, detail="Missing firmware file"
            )
        fw_name, fw_content = next(iter(parts.items()))
        flash_fw = (
            FlashBinaryFirmware.model_validate_json(flash_json)
            if flash_json is not None
            else FlashBinaryFirmware()
        )
        return await service.send_cmd_update_binary_nodes(
            id, current_user.login or "", fw_name, fw_content, flash_fw
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise _err(exc)


@router.post("/{id}/nodes/flash/{name}")
async def send_firmware_update_nodes(
    id: int,
    name: str,
    body: dict | list | None = Body(default=None),
    current_user: User = Depends(require_scopes("experiments")),
    service: NodesService = Depends(get_nodes_service),
):
    try:
        return await service.send_firmware_update_nodes(
            id, current_user.login or "", name, _body_list(body, "nodes")
        )
    except Exception as exc:
        raise _err(exc)


@router.post("/{id}/nodes/flash")
async def send_cmd_update_nodes(
    id: int,
    request: Request,
    current_user: User = Depends(require_scopes("experiments")),
    service: NodesService = Depends(get_nodes_service),
):
    try:
        parts = await _parse_multipart(request)
        # ["node", ...]; absent = all experiment nodes
        nodes_json = _pop_json_part(parts, lambda d: isinstance(d, list))
        cmd_nodes = json.loads(nodes_json) if nodes_json else []
        if not parts:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, detail="Missing firmware file"
            )
        fw_name, fw_content = next(iter(parts.items()))
        return await service.send_cmd_update_nodes(
            id, current_user.login or "", fw_name, fw_content, cmd_nodes
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise _err(exc)


@router.post("/{id}/nodes/monitoring/{name}")
async def send_cmd_profile_nodes(
    id: int,
    name: str,
    body: dict | list | None = Body(default=None),
    current_user: User = Depends(require_scopes("experiments")),
    service: NodesService = Depends(get_nodes_service),
):
    try:
        return await service.send_cmd_profile_nodes(
            id, current_user.login or "", name, _body_list(body, "nodes")
        )
    except Exception as exc:
        raise _err(exc)


@router.post("/{id}/nodes/monitoring")
async def send_load_profile_nodes(
    id: int,
    request: Request,
    current_user: User = Depends(require_scopes("experiments")),
    service: NodesService = Depends(get_nodes_service),
):
    try:
        parts = await _parse_multipart(request)
        # ["node", ...]; absent = all experiment nodes
        nodes_json = _pop_json_part(parts, lambda d: isinstance(d, list))
        cmd_nodes = json.loads(nodes_json) if nodes_json else []
        if not parts:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, detail="Missing profile file"
            )
        profile_json = next(iter(parts.values()))
        return await service.send_load_profile_nodes(
            id, current_user.login or "", profile_json, cmd_nodes
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise _err(exc)


@router.post("/{id}/nodes/{cmd}")
async def send_cmd_nodes(
    id: int,
    cmd: str,
    body: dict | list | None = Body(default=None),
    current_user: User = Depends(require_scopes("experiments")),
    service: NodesService = Depends(get_nodes_service),
):
    if cmd not in _NODE_COMMANDS:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, detail=f"Invalid command: {cmd}"
        )
    cmd = _NODE_COMMAND_ALIASES.get(cmd, cmd)
    try:
        return await service.send_cmd_nodes(
            id, current_user.login or "", cmd, _body_list(body, "nodes")
        )
    except Exception as exc:
        raise _err(exc)
