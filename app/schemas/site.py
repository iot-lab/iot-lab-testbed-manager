# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

from collections import defaultdict

from pydantic import BaseModel, ConfigDict

from app.schemas.node import PropertyName


class SiteArchi(BaseModel):
    archi: str
    total: int
    mobile: int


class Site(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    site: str
    archis: list[SiteArchi] | None = None

    @classmethod
    def from_node_properties(
        cls, site: str, nodes_props: list[dict[str, str]]
    ) -> "Site":
        mobile_nodes: set[str] = set()
        by_archi: dict[str, list[str]] = defaultdict(list)
        for prop in nodes_props:
            na = prop.get(PropertyName.network_address, "")
            if prop.get(PropertyName.mobile) == "1":
                mobile_nodes.add(na)
            archi = prop.get(PropertyName.archi, "")
            by_archi[archi].append(na)
        archis = [
            SiteArchi(
                archi=archi,
                total=len(node_list),
                mobile=len([n for n in node_list if n in mobile_nodes]),
            )
            for archi, node_list in by_archi.items()
        ]
        return cls(site=site, archis=archis)


class Sites(BaseModel):
    items: list[Site]

    @classmethod
    def from_site_names(cls, site_names: list[str]) -> "Sites":
        return cls(items=[Site(site=s) for s in site_names])

    @classmethod
    def from_node_properties(
        cls, sites_props: dict[str, list[dict[str, str]]]
    ) -> "Sites":
        return cls(
            items=[
                Site.from_node_properties(site, props)
                for site, props in sites_props.items()
            ]
        )
