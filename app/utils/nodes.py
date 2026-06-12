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
