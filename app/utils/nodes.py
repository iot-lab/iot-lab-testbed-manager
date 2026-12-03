# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

import json
from collections import defaultdict


def get_site(network_address: str) -> str:
    parts = network_address.split(".")
    return parts[1] if len(parts) > 1 else ""


def get_archi(network_address: str) -> str:
    return network_address.split(".")[0].split("-")[0]


def get_node_id(network_address: str) -> int:
    first = network_address.split(".")[0]
    parts = first.split("-")
    try:
        return int(parts[-1])
    except (ValueError, IndexError):
        return 0


def node_sort_key(network_address: str) -> tuple[str, str, int, str]:
    """Order nodes by site, archi then numeric id (m3-2 before m3-10)."""
    return (
        get_site(network_address),
        get_archi(network_address),
        get_node_id(network_address),
        network_address,
    )


def nodes_by_result(ret: dict[str, dict[str, str]]) -> dict[str, list[str]]:
    """Returns {ret code: [sorted nodes]} from site managers {ret code: {node: output}}.

    The web portal and the CLI expect node lists, as the Java service returned.
    """
    return {str(code): sorted(nodes, key=node_sort_key) for code, nodes in ret.items()}


def nodes_by_site(nodes: list[str]) -> dict[str, list[str]]:
    result: dict[str, list[str]] = defaultdict(list)
    for node in nodes:
        result[get_site(node)].append(node)
    return dict(result)


def nodes_request_by_site(nodes: list[str]) -> dict[str, str]:
    """Returns {site: json_array_of_nodes} for dispatch POST."""
    return {site: json.dumps(ns) for site, ns in nodes_by_site(nodes).items()}


def nodes_update_request_by_site(nodes: list[str], update_json: str) -> dict[str, str]:
    """Returns {site: {"nodes": [...], "update": {...}}} for profile dispatch."""
    update = json.loads(update_json)
    result = {}
    for site, ns in nodes_by_site(nodes).items():
        result[site] = json.dumps({"nodes": ns, "update": update})
    return result


def nodes_id_by_archi(nodes: list[str]) -> dict[str, list[int]]:
    result: dict[str, list[int]] = defaultdict(list)
    for node in nodes:
        result[get_archi(node)].append(get_node_id(node))
    return {archi: sorted(ids) for archi, ids in result.items()}
