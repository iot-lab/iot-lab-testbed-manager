# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

from collections import defaultdict

from pydantic import BaseModel

from app.schemas.oar import Resource


def _node_ids_to_range_string(node_ids: list[int]) -> str:
    """Convert sorted node IDs to a compact range string, e.g. [1,2,3] -> '1-3'."""
    if not node_ids:
        return ""
    ids = sorted(node_ids)
    result = ""
    prev = ids[0]
    in_range = False
    for cur in ids[1:]:
        if cur - prev == 1:
            if not in_range:
                result += f"{prev}-"
                in_range = True
        else:
            result += f"{prev}+"
            in_range = False
        prev = cur
    result += str(prev)
    return result


class State(BaseModel):
    state: str
    ids: str


class NodesArchi(BaseModel):
    archi: str
    states: list[State]

    @classmethod
    def from_resources(cls, archi: str, resources: list[Resource]) -> "NodesArchi":
        by_state: dict[str, list[int]] = defaultdict(list)
        for res in resources:
            if res.state and res.network_address:
                node_part = res.network_address.split(".")[0]
                parts = node_part.split("-")
                try:
                    node_id = int(parts[-1])
                    by_state[res.state].append(node_id)
                except ValueError:
                    pass
        states = [
            State(state=s, ids=_node_ids_to_range_string(sorted(ids)))
            for s, ids in by_state.items()
        ]
        return cls(archi=archi, states=states)


class NodesSite(BaseModel):
    site: str
    archis: list[NodesArchi]

    @classmethod
    def from_resources(cls, site: str, resources: list[Resource]) -> "NodesSite":
        by_archi: dict[str, list[Resource]] = defaultdict(list)
        for res in resources:
            if res.archi:
                by_archi[res.archi].append(res)
        archis = [
            NodesArchi.from_resources(archi, res_list)
            for archi, res_list in by_archi.items()
        ]
        return cls(site=site, archis=archis)


class NodesSites(BaseModel):
    items: list[NodesSite]

    @classmethod
    def from_resources(cls, resources: list[Resource]) -> "NodesSites":
        by_site: dict[str, list[Resource]] = defaultdict(list)
        for res in resources:
            if res.site:
                by_site[res.site].append(res)
        sites = [
            NodesSite.from_resources(site, res_list)
            for site, res_list in by_site.items()
        ]
        return cls(items=sites)
