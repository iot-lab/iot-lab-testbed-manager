import re
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.common import FILE_NAME_PATTERN, NAME_PATTERN
from app.schemas.node import AliasNodes
from app.schemas.profile import Profile


class FirmwareFormat(StrEnum):
    ELF = "ELF"
    HEX = "HEX"
    BIN = "BIN"
    UNKNOWN = "UNKNOWN"


class FirmwareAssociation(BaseModel):
    firmwarename: str | None = None
    nodes: list[str] | None = None

    def check_firmware_name(self) -> bool:
        return bool(
            self.firmwarename and re.match(FILE_NAME_PATTERN, self.firmwarename)
        )


class ProfileAssociation(BaseModel):
    profilename: str | None = None
    nodes: list[str] | None = None

    def check_profile_name(self) -> bool:
        return bool(self.profilename and re.match(NAME_PATTERN, self.profilename))


class ScriptAssociation(BaseModel):
    scriptname: str | None = None
    sites: list[str] = Field(default_factory=list)

    def get_script_sites(self) -> set[str]:
        return {s.split(".")[0] for s in self.sites}

    def check_script_name(self) -> bool:
        return bool(self.scriptname and re.match(FILE_NAME_PATTERN, self.scriptname))


class ScriptConfigAssociation(BaseModel):
    scriptconfigname: str | None = None
    sites: list[str] = Field(default_factory=list)

    def get_script_sites(self) -> set[str]:
        return {s.split(".")[0] for s in self.sites}

    def check_script_config_name(self) -> bool:
        return bool(
            self.scriptconfigname and re.match(FILE_NAME_PATTERN, self.scriptconfigname)
        )


class SiteAssociations(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    script: list[ScriptAssociation] | None = Field(None, alias="script")
    scriptconfig: list[ScriptConfigAssociation] | None = Field(
        None, alias="scriptconfig"
    )

    def check_site_associations(self, exp_sites: set[str]) -> None:
        script_sites: set[str] = set()
        script_config_sites: set[str] = set()
        if self.script:
            for sa in self.script:
                if not sa.check_script_name():
                    raise ValueError("Invalid script name")
                if not sa.sites:
                    sa.sites = list(exp_sites)
                for site in sa.get_script_sites():
                    if site in script_sites:
                        raise ValueError(
                            f"Only one script execution allowed for {site} site"
                        )
                    if site not in exp_sites:
                        raise ValueError(f"No Running experiment on {site} site")
                    script_sites.add(site)
        if self.scriptconfig:
            for sca in self.scriptconfig:
                if not sca.check_script_config_name():
                    raise ValueError("Invalid script config name")
                if not sca.sites:
                    sca.sites = list(exp_sites)
                for site in sca.get_script_sites():
                    if site in script_config_sites:
                        raise ValueError(
                            f"Only one script execution allowed for {site} site"
                        )
                    if site not in exp_sites:
                        raise ValueError(f"No Running experiment on {site} site")
                    script_config_sites.add(site)
        if script_config_sites - script_sites:
            raise ValueError(
                "You have a script configuration without a script execution on a site"
            )


class FlashBinaryFirmware(BaseModel):
    nodes: list[str] = Field(default_factory=list)
    offset: int = 0

    def check_offset(self) -> bool:
        return self.offset > 0


class WsToken(BaseModel):
    token: str


class _ExperimentBase(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    duration: int | None = None
    name: str | None = None
    reservation: str | None = None
    firmwareassociations: list[FirmwareAssociation] | None = None
    profileassociations: list[ProfileAssociation] | None = None
    siteassociations: SiteAssociations | None = None
    profiles: dict[str, Profile] | None = None

    def get_firmware_names(self) -> set[str]:
        if not self.firmwareassociations:
            return set()
        return {fa.firmwarename for fa in self.firmwareassociations if fa.firmwarename}

    def get_profile_names(self) -> set[str]:
        if not self.profileassociations:
            return set()
        return {pa.profilename for pa in self.profileassociations if pa.profilename}

    def get_script_names(self) -> set[str]:
        if not self.siteassociations or not self.siteassociations.script:
            return set()
        return {sa.scriptname for sa in self.siteassociations.script if sa.scriptname}

    def get_script_config_names(self) -> set[str]:
        if not self.siteassociations or not self.siteassociations.scriptconfig:
            return set()
        return {
            sca.scriptconfigname
            for sca in self.siteassociations.scriptconfig
            if sca.scriptconfigname
        }

    def check_base(self) -> None:
        if not self.duration or self.duration <= 0:
            raise ValueError("Invalid experiment duration (minutes)")
        if self.name and not re.match(NAME_PATTERN, self.name):
            raise ValueError("Invalid experiment name")


class PhysicalNodesExperiment(_ExperimentBase):
    type: Literal["physical"] = "physical"
    nodes: list[str] | None = None

    def get_nodes_string(self) -> str:
        if not self.nodes:
            return ""
        nodes_list = ", ".join(f"'{n}'" for n in self.nodes)
        return f"{{network_address in ({nodes_list})}}/nodes={len(self.nodes)}"

    def check_nodes(self, nodes_properties: dict[str, dict[str, str]]) -> set[str]:
        if not self.nodes:
            raise ValueError("Invalid experiment nodes part")
        unknown = {n for n in self.nodes if n not in nodes_properties}
        if unknown:
            raise ValueError(f"Invalid experiment nodes part: {unknown}")
        return set(self.nodes)

    def get_sites(self, nodes_properties: dict[str, dict[str, str]]) -> set[str]:
        return {
            nodes_properties[n]["site"]
            for n in (self.nodes or [])
            if n in nodes_properties
        }


class AliasNodesExperiment(_ExperimentBase):
    type: Literal["alias"] = "alias"
    nodes: list[AliasNodes] | None = None

    def get_nodes_string(
        self, cluster_sizes: dict[str, int | None] | None = None
    ) -> str:
        parts = []
        for node in self.nodes or []:
            cs = (cluster_sizes or {}).get(node.alias or "")
            parts.append(node.get_nodes_string(cs))
        return "+".join(parts)

    def get_physical_experiment(
        self, exp_nodes_props: list[dict[str, str]]
    ) -> "PhysicalNodesExperiment":
        """Resolve alias nodes to physical nodes using job-assigned node properties."""
        pool = list(exp_nodes_props)
        alias_physical: dict[str, set[str]] = {}

        for alias_node in self.nodes or []:
            alias_props = alias_node.get_alias_properties()
            physical: set[str] = set()
            for _ in range(alias_node.nbnodes or 0):
                for prop in pool:
                    if all(prop.get(k) == v for k, v in alias_props.items()):
                        physical.add(prop["network_address"])
                        pool.remove(prop)
                        break
            alias_physical[alias_node.alias or ""] = physical

        all_nodes = sorted({n for ns in alias_physical.values() for n in ns})
        phys = PhysicalNodesExperiment(
            duration=self.duration,
            name=self.name,
            reservation=self.reservation,
            profiles=self.profiles,
            siteassociations=self.siteassociations,
            nodes=all_nodes,
        )
        if self.firmwareassociations:
            phys.firmwareassociations = [
                FirmwareAssociation(
                    firmwarename=fa.firmwarename,
                    nodes=sorted(
                        {
                            n
                            for a in (fa.nodes or [])
                            for n in alias_physical.get(a, set())
                        }
                    ),
                )
                for fa in self.firmwareassociations
            ]
        if self.profileassociations:
            phys.profileassociations = [
                ProfileAssociation(
                    profilename=pa.profilename,
                    nodes=sorted(
                        {
                            n
                            for a in (pa.nodes or [])
                            for n in alias_physical.get(a, set())
                        }
                    ),
                )
                for pa in self.profileassociations
            ]
        return phys

    def check_nodes(self, nodes_properties: dict[str, dict[str, str]]) -> set[str]:
        if not self.nodes:
            raise ValueError("Invalid experiment nodes part")
        aliases: set[str] = set()
        for node in self.nodes:
            if not node.alias or node.nbnodes is None or node.properties is None:
                raise ValueError("Invalid experiment nodes part")
            if (
                not node.properties.mobile
                or not node.properties.archi
                or not node.properties.site
            ):
                raise ValueError("Properties archi, site and mobile are mandatory")
            if node.alias in aliases:
                raise ValueError("Invalid nodes part with the same alias")
            aliases.add(node.alias)
            if node.nbnodes <= 0:
                raise ValueError("Number of nodes must be positive")
        return aliases

    def get_sites(self, nodes_properties: dict[str, dict[str, str]]) -> set[str]:
        return {
            node.properties.site
            for node in (self.nodes or [])
            if node.properties and node.properties.site
        }


AnyExperiment = Annotated[
    PhysicalNodesExperiment | AliasNodesExperiment,
    Field(discriminator="type"),
]


class ExperimentSite(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    owner: str | None = None
    nodes: set[str] = Field(default_factory=set)
    duration: int | None = None
    firmwareassociations: list[FirmwareAssociation] = Field(default_factory=list)
    profileassociations: list[ProfileAssociation] = Field(default_factory=list)
    siteassociations: SiteAssociations | None = None
    profiles: dict[str, Profile] = Field(default_factory=dict)

    def get_firmware_names(self) -> set[str]:
        return {fa.firmwarename for fa in self.firmwareassociations if fa.firmwarename}

    def get_script_names(self) -> set[str]:
        if not self.siteassociations or not self.siteassociations.script:
            return set()
        return {sa.scriptname for sa in self.siteassociations.script if sa.scriptname}

    def get_script_config_names(self) -> set[str]:
        if not self.siteassociations or not self.siteassociations.scriptconfig:
            return set()
        return {
            sca.scriptconfigname
            for sca in self.siteassociations.scriptconfig
            if sca.scriptconfigname
        }
