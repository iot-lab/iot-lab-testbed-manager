# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.common import ARCHI_RADIO_PATTERN, NodeRef


class PropertyName(StrEnum):
    archi = "archi"
    mobile = "mobile"
    network_address = "network_address"
    site = "site"
    state = "state"
    mobility_type = "mobility_type"
    uid = "uid"
    x = "x"
    y = "y"
    z = "z"
    production = "production"
    camera = "camera"
    power_control = "power_control"
    power_consumption = "power_consumption"
    radio_sniffing = "radio_sniffing"
    gpio = "gpio"


class AliasProperties(BaseModel):
    archi: str | None = Field(default=None, pattern=ARCHI_RADIO_PATTERN)
    site: str | None = None
    mobile: bool | None = None


class AliasNodes(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    alias: NodeRef | None = None
    nbnodes: int | None = None
    properties: AliasProperties | None = None

    def get_alias_properties(self) -> dict[str, str]:
        """Node properties an assigned resource must match for this alias."""
        if not self.properties:
            return {}
        props = {
            PropertyName.site: self.properties.site or "",
            PropertyName.archi: self.properties.archi or "",
        }
        if self.properties.mobile is not None:
            props[PropertyName.mobile] = "1" if self.properties.mobile else "0"
        return props

    def get_nodes_string(self, clustersize: int | None = None) -> str:
        parts = []
        if self.properties:
            parts.append(f"site='{self.properties.site}'")
            parts.append(f"archi='{self.properties.archi}'")
            if self.properties.mobile is not None:
                mobile = "1" if self.properties.mobile else "0"
                parts.append(f"mobile='{mobile}'")
        resource = "{" + " AND ".join(parts) + "}"
        if clustersize is not None:
            resource += f"/cluster_{clustersize}=1"
        resource += f"/nodes={self.nbnodes}"
        return resource
