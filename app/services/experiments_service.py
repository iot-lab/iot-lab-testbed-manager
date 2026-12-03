# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Read-only experiment/nodes queries — list, inventory, Drawgantt."""

from collections import defaultdict
from datetime import datetime

from app.clients.oar_client import OarClient
from app.schemas.nodes import NodesSites
from app.schemas.oar import JobDetails, NodeState, Resource
from app.schemas.site import Sites


class ExperimentsService:
    def __init__(self, oar_client: OarClient):
        self._oar = oar_client

    async def get_running_experiments(
        self, limit: str, offset: str
    ) -> list[JobDetails]:
        return await self._oar.get_jobs_details(
            "Running,Launching", limit, offset, include_nodes=True
        )

    async def get_experiments(
        self,
        states: str,
        limit: str,
        offset: str,
        include_nodes: bool,
    ) -> list[JobDetails]:
        return await self._oar.get_jobs_details(
            states, limit, offset, include_nodes=include_nodes
        )

    async def get_user_experiments(
        self,
        user_login: str,
        states: str,
        limit: str,
        offset: str,
    ) -> list[JobDetails]:
        return await self._oar.get_jobs_details(
            states, limit, offset, include_nodes=False, user_login=user_login
        )

    async def get_nodes(
        self, user_login: str, site: str, archi: str, state: str
    ) -> list[Resource]:
        return await self._oar.get_resources(user_login, site, archi, state)

    async def get_nodes_id(
        self, user_login: str, site: str, archi: str, state: str
    ) -> NodesSites:
        resources = await self.get_nodes(user_login, site, archi, state)
        return NodesSites.from_resources(resources)

    async def get_nodes_drawgantt(
        self, start: datetime, stop: datetime
    ) -> list[NodeState]:
        return await self._oar.get_resources_states_db(start, stop)

    async def get_experiments_drawgantt(
        self, start: datetime, stop: datetime
    ) -> list[JobDetails]:
        return await self._oar.get_jobs_details_db(start, stop)

    async def get_experiments_total(self) -> dict:
        return await self._oar.get_jobs_total()

    async def get_experiments_total_user(self, user_login: str) -> dict:
        return await self._oar.get_jobs_total(user_login)

    async def get_sites(self) -> Sites:
        by_na = await self._oar.get_nodes_properties_by_na()
        site_names = {props["site"] for props in by_na.values() if "site" in props}
        return Sites.from_site_names(site_names)

    async def get_sites_details(self) -> Sites:
        by_na = await self._oar.get_nodes_properties_by_na()
        by_site: dict[str, list[dict[str, str]]] = defaultdict(list)
        for props in by_na.values():
            site = props.get("site")
            if site:
                by_site[site].append(props)
        return Sites.from_node_properties(by_site)
