# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

import re
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.common import FILE_NAME_PATTERN, NAME_PATTERN, NodeRef
from app.schemas.node import AliasNodes
from app.schemas.profile import Profile
from app.schemas.site_images import (
    DEFAULT_IMAGE,
    OCI,
    OCI_PREFIX,
    YOCTO_PREFIX,
    ArchiImages,
    archi_base,
    image_offered,
    offered_images,
)
from app.schemas.streaming import StreamingDestinationAccess


class FirmwareFormat(StrEnum):
    ELF = "ELF"
    HEX = "HEX"
    BIN = "BIN"
    UNKNOWN = "UNKNOWN"


class FirmwareAssociation(BaseModel):
    firmwarename: str | None = None
    nodes: list[NodeRef] | None = None

    def check_firmware_name(self) -> bool:
        return bool(
            self.firmwarename and re.match(FILE_NAME_PATTERN, self.firmwarename)
        )


class ProfileAssociation(BaseModel):
    profilename: str | None = None
    nodes: list[NodeRef] | None = None

    def check_profile_name(self) -> bool:
        return bool(self.profilename and re.match(NAME_PATTERN, self.profilename))


# Open Linux image of a user, e.g. docker.io/<namespace>/<image>:<tag>: an
# OCI reference, [registry/]path[:tag][@sha256:digest]. The site checks the
# registry, the platform and the size (iotlab-user-image of iot-lab-install).
IMAGE_NAME_PATTERN = (
    r"^(?:[a-z0-9.-]+(?::[0-9]+)?/)?"
    r"[a-z0-9]+(?:[._-][a-z0-9]+)*(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)*"
    r"(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?"
    r"(?:@sha256:[0-9a-f]{64})?$"
)
IMAGE_NAME_MAX_LENGTH = 255
# Yocto distro of image=yocto:<distro>
DISTRO_PATTERN = r"^[a-z][a-z0-9]*$"
# Characters of an invalid image shown in a refusal
_IMAGE_SHOWN = 100


def normalize_image(value: str) -> str:
    """Image of open Linux nodes (image=): yocto:<distro>, oci (the OCI image
    of the site) or oci:<reference> (an image of the user); a bare reference
    is read as oci:<reference> (deprecated, CLI 3.4.0 and portal 1.5).
    "default" (the default image of the node) is kept as the site managers
    read it. ValueError on another value.

    >>> normalize_image("docker.io/a/b:1")
    'oci:docker.io/a/b:1'
    """
    if value in (DEFAULT_IMAGE, OCI):
        return value
    if value.startswith(YOCTO_PREFIX):
        if re.match(DISTRO_PATTERN, value[len(YOCTO_PREFIX) :]):
            return value
    else:
        reference = value.removeprefix(OCI_PREFIX)
        if len(reference) <= IMAGE_NAME_MAX_LENGTH and re.match(
            IMAGE_NAME_PATTERN, reference
        ):
            return f"{OCI_PREFIX}{reference}"
    raise ValueError(
        f"Invalid image {value[:_IMAGE_SHOWN]!r}, "
        "expected yocto:<distro>, oci or oci:<reference>"
    )


class ImageAssociation(BaseModel):
    """Nodes booting an open Linux image: a Yocto distro, the OCI image of
    the site or an image of the user (normalize_image)"""

    imagename: str | None = None
    nodes: list[NodeRef] | None = None

    @field_validator("imagename")
    @classmethod
    def _normalize(cls, value: str | None) -> str | None:
        """Normalized image; an invalid one is kept as sent, refused by
        check_image_name with its reason at submission (an experiment
        stored before stays readable)"""
        if value is None:
            return None
        try:
            return normalize_image(value)
        except ValueError:
            return value

    def check_image_name(self) -> bool:
        try:
            normalize_image(self.imagename or "")
        except ValueError:
            return False
        return True

    def is_choice(self) -> bool:
        """Whether the nodes boot another image than their default"""
        return bool(self.imagename) and self.imagename != DEFAULT_IMAGE


class Associations(BaseModel):
    """Named associations of the nodes (iotlab-experiment submit -l
    ...,<name>=<value>): only image is used, the others are kept as sent"""

    model_config = ConfigDict(extra="allow")

    image: list[ImageAssociation] | None = None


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


class StreamingAccess(BaseModel):
    """Experiment token and owner, for the streaming proxy of the streamed
    measures. account_id: the owner uidNumber (database tenant)."""

    token: str
    owner: str
    account_id: int
    # destinations of the owner, with their secrets
    destinations: list[StreamingDestinationAccess] = Field(default_factory=list)


class _ExperimentBase(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    duration: int | None = None
    name: str | None = None
    # Epoch seconds from the webportal and the CLI (the Java service held a
    # Date); a pre-formatted "YYYY-MM-DD HH:MM:SS" string is accepted too.
    reservation: int | str | None = None
    firmwareassociations: list[FirmwareAssociation] | None = None
    profileassociations: list[ProfileAssociation] | None = None
    siteassociations: SiteAssociations | None = None
    associations: Associations | None = None
    profiles: dict[str, Profile] | None = None

    @model_validator(mode="before")
    @classmethod
    def _portal_image_associations(cls, data: Any) -> Any:
        """Top-level imageassociations (deprecated), merged into
        associations.image: compatibility for the API clients sending it
        (no released portal does, portal 1.5 sends associations.image)"""
        if not isinstance(data, dict) or "imageassociations" not in data:
            return data
        data = dict(data)
        portal = data.pop("imageassociations") or []
        if not portal:
            return data
        associations = data.get("associations") or {}
        if isinstance(associations, Associations):
            associations = associations.model_dump(exclude_none=True)
        associations = dict(associations)
        associations["image"] = [*(associations.get("image") or []), *portal]
        data["associations"] = associations
        return data

    def get_image_associations(self) -> list[ImageAssociation]:
        if not self.associations or not self.associations.image:
            return []
        return self.associations.image

    def get_firmware_names(self) -> set[str]:
        if not self.firmwareassociations:
            return set()
        return {fa.firmwarename for fa in self.firmwareassociations if fa.firmwarename}

    def get_profile_names(self) -> set[str]:
        if not self.profileassociations:
            return set()
        return {pa.profilename for pa in self.profileassociations if pa.profilename}

    def get_streaming_nodes_count(self) -> int:
        """Nodes whose profile streams the measures (profiles inline, after
        check_profile_associations)"""
        count = 0
        for pa in self.profileassociations or []:
            profile = (self.profiles or {}).get(pa.profilename or "")
            if profile is None or not profile.is_streaming():
                continue
            count += sum(self._nodes_count(node) for node in pa.nodes or [])
        return count

    def _nodes_count(self, node: str) -> int:
        """Nodes of an experiment node reference"""
        return 1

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

    def check_firmware_associations(
        self,
        exp_firmwares: dict[str, str],
        exp_nodes: set[str],
        archi_by_node: dict[str, str],
    ) -> None:
        """Validate firmware associations against attached firmware files.

        `exp_firmwares` maps firmware name -> detected format (ELF/HEX/BIN).
        """
        if not self.firmwareassociations:
            return
        if not exp_firmwares:
            raise ValueError("You must attach firmware files")
        fa_nodes: set[str] = set()
        for fa in self.firmwareassociations:
            if not fa.check_firmware_name():
                raise ValueError("Invalid firmware file name")
            if fa.firmwarename not in exp_firmwares:
                raise ValueError(f"You must attach firmware {fa.firmwarename} file")
            for node in fa.nodes or []:
                if node not in exp_nodes:
                    raise ValueError(f"{node} is not present in experiment nodes part")
                if node in fa_nodes:
                    raise ValueError(f"{node} is associated with several firmwares")
                fa_nodes.add(node)
                archi = archi_by_node.get(node, "")
                if "custom" in archi or "m3" in archi:
                    continue
                if "a8" in archi or "des" in archi:
                    raise ValueError(
                        f"Firmware association is not available for {archi} nodes"
                    )

    def check_image_associations(self, exp_nodes: set[str]) -> None:
        """Valid images, on nodes of the experiment, one image per node.
        Which nodes can boot an image is checked against the offers of their
        site (check_image_offers)."""
        img_nodes: set[str] = set()
        for ia in self.get_image_associations():
            if ia.imagename is None:
                raise ValueError(
                    "Invalid image None, expected yocto:<distro>, oci or "
                    "oci:<reference>"
                )
            normalize_image(ia.imagename)
            for node in ia.nodes or []:
                if node not in exp_nodes:
                    raise ValueError(f"{node} is not present in experiment nodes part")
                if node in img_nodes:
                    raise ValueError(f"{node} is associated with several images")
                img_nodes.add(node)

    def get_image_sites(self, nodes_properties: dict[str, dict[str, str]]) -> set[str]:
        """Sites of the nodes choosing another image than their default"""
        site_by_node = self._site_by_node(nodes_properties)
        return {
            site_by_node[node]
            for ia in self.get_image_associations()
            if ia.is_choice()
            for node in ia.nodes or []
            if node in site_by_node
        }

    def check_images_per_site(
        self, nodes_properties: dict[str, dict[str, str]], max_images: int
    ) -> None:
        """At most max_images different images chosen per site (the default
        image not counted): the nodes of a group of nodes share one root
        with the groups choosing the same image"""
        site_by_node = self._site_by_node(nodes_properties)
        images_by_site: dict[str, set[str]] = {}
        for ia in self.get_image_associations():
            if not ia.is_choice():
                continue
            for node in ia.nodes or []:
                if node in site_by_node:
                    images_by_site.setdefault(site_by_node[node], set()).add(
                        ia.imagename or ""
                    )
        for site, images in sorted(images_by_site.items()):
            if len(images) > max_images:
                raise ValueError(
                    f"{site}: at most {max_images} different images per "
                    f"experiment, got {len(images)}: {', '.join(sorted(images))}"
                )

    def check_image_offers(
        self,
        nodes_properties: dict[str, dict[str, str]],
        offers: dict[str, dict[str, ArchiImages]],
    ) -> None:
        """Images chosen offered by the site of each node for its archi
        (offers: per site, the answer of its site manager); after
        check_experiment. On a site absent from offers (its offers are
        unknown) the images of the users are accepted as before the image
        choice, yocto:<distro> and oci refused."""
        archi_by_node = self._archi_by_node(nodes_properties)
        site_by_node = self._site_by_node(nodes_properties)
        for ia in self.get_image_associations():
            if not ia.is_choice():
                continue
            image = ia.imagename or ""
            for node in ia.nodes or []:
                site = site_by_node.get(node, "")
                archi = archi_base(archi_by_node.get(node, ""))
                if site not in offers:
                    if image.startswith(YOCTO_PREFIX) or image == OCI:
                        raise ValueError(
                            f"{self._node_label(node)}: image {image} refused, "
                            f"images of site {site} unavailable"
                        )
                    continue
                site_offers = offers[site]
                if not image_offered(site_offers, archi, image):
                    raise ValueError(
                        f"{self._node_label(node)}: image {image} not offered "
                        f"on {site} for "
                        f"{archi} nodes (offered: "
                        f"{offered_images(site_offers.get(archi))})"
                    )

    def check_profile_associations(
        self,
        exp_profiles: dict[str, "Profile"],
        exp_nodes: set[str],
        archi_by_node: dict[str, str],
    ) -> None:
        """Validate profile associations and pull referenced profiles inline."""
        if not self.profileassociations:
            return
        pa_nodes: set[str] = set()
        for pa in self.profileassociations:
            if not pa.check_profile_name():
                raise ValueError("Invalid profile name")
            name = pa.profilename or ""
            if not self.profiles or name not in self.profiles:
                if name not in exp_profiles:
                    raise ValueError(f"Profile {name} doesn't exist")
                if self.profiles is None:
                    self.profiles = {}
                self.profiles[name] = exp_profiles[name]
            profile = self.profiles[name]
            for node in pa.nodes or []:
                if node not in exp_nodes:
                    raise ValueError(f"{node} is not present in experiment nodes part")
                if node in pa_nodes:
                    raise ValueError(f"{node} is associated with several profiles")
                pa_nodes.add(node)
                archi = archi_by_node.get(node, "")
                if "des" in archi:
                    raise ValueError(
                        "Profile association is not available for DES nodes"
                    )
                if "m3" in archi and profile.nodearch != "m3":
                    raise ValueError(f"Invalid profile type for {node}")
                if "a8" in archi and profile.nodearch != "a8":
                    raise ValueError(f"Invalid profile type for {node}")

    def check_experiment(
        self,
        nodes_properties: dict[str, dict[str, str]],
        exp_firmwares: dict[str, str],
        exp_profiles: dict[str, "Profile"],
    ) -> None:
        """Full coherence check run at submission time (see Java checkExperiment)."""
        self.check_base()
        exp_nodes = self.check_nodes(nodes_properties)
        archi_by_node = self._archi_by_node(nodes_properties)
        self.check_firmware_associations(exp_firmwares, exp_nodes, archi_by_node)
        self.check_profile_associations(exp_profiles, exp_nodes, archi_by_node)
        self.check_image_associations(exp_nodes)
        if self.siteassociations:
            self.siteassociations.check_site_associations(
                self.get_sites(nodes_properties)
            )
        if self.profiles:
            for profile in self.profiles.values():
                profile.validate_fields()

    def check_nodes(self, nodes_properties: dict[str, dict[str, str]]) -> set[str]:
        raise NotImplementedError

    def _archi_by_node(
        self, nodes_properties: dict[str, dict[str, str]]
    ) -> dict[str, str]:
        """Map each experiment node/alias to its archi string."""
        raise NotImplementedError

    def get_sites(self, nodes_properties: dict[str, dict[str, str]]) -> set[str]:
        raise NotImplementedError

    def _site_by_node(
        self, nodes_properties: dict[str, dict[str, str]]
    ) -> dict[str, str]:
        """Map each experiment node/alias to its site."""
        raise NotImplementedError

    def _node_label(self, node: str) -> str:
        """Node or alias as named in a refusal"""
        return node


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

    def _archi_by_node(
        self, nodes_properties: dict[str, dict[str, str]]
    ) -> dict[str, str]:
        return {
            n: nodes_properties[n].get("archi", "")
            for n in (self.nodes or [])
            if n in nodes_properties
        }

    def get_sites(self, nodes_properties: dict[str, dict[str, str]]) -> set[str]:
        return {
            nodes_properties[n]["site"]
            for n in (self.nodes or [])
            if n in nodes_properties
        }

    def _site_by_node(
        self, nodes_properties: dict[str, dict[str, str]]
    ) -> dict[str, str]:
        return {
            n: nodes_properties[n].get("site", "")
            for n in (self.nodes or [])
            if n in nodes_properties
        }


class AliasNodesExperiment(_ExperimentBase):
    type: Literal["alias"] = "alias"
    nodes: list[AliasNodes] | None = None

    def _nodes_count(self, node: str) -> int:
        """Nodes of an alias"""
        return sum(n.nbnodes or 0 for n in self.nodes or [] if n.alias == node)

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
        image_assocs = self.get_image_associations()
        if image_assocs:
            phys.associations = Associations(
                image=[
                    ImageAssociation(
                        imagename=ia.imagename,
                        nodes=sorted(
                            {
                                n
                                for a in (ia.nodes or [])
                                for n in alias_physical.get(a, set())
                            }
                        ),
                    )
                    for ia in image_assocs
                ]
            )
        return phys

    def check_nodes(self, nodes_properties: dict[str, dict[str, str]]) -> set[str]:
        if not self.nodes:
            raise ValueError("Invalid experiment nodes part")
        aliases: set[str] = set()
        for node in self.nodes:
            if not node.alias or node.nbnodes is None or node.properties is None:
                raise ValueError("Invalid experiment nodes part")
            # mobile is optional (mobile robots are gone from the testbed);
            # when given it is still used to select the nodes
            if not node.properties.archi or not node.properties.site:
                raise ValueError("Properties archi and site are mandatory")
            if node.alias in aliases:
                raise ValueError("Invalid nodes part with the same alias")
            aliases.add(node.alias)
            if node.nbnodes <= 0:
                raise ValueError("Number of nodes must be positive")
        return aliases

    def _archi_by_node(
        self, nodes_properties: dict[str, dict[str, str]]
    ) -> dict[str, str]:
        return {
            (node.alias or ""): (
                str(node.properties.archi) if node.properties.archi else ""
            )
            for node in (self.nodes or [])
            if node.properties
        }

    def get_sites(self, nodes_properties: dict[str, dict[str, str]]) -> set[str]:
        return {
            node.properties.site
            for node in (self.nodes or [])
            if node.properties and node.properties.site
        }

    def _site_by_node(
        self, nodes_properties: dict[str, dict[str, str]]
    ) -> dict[str, str]:
        return {
            (node.alias or ""): node.properties.site or ""
            for node in (self.nodes or [])
            if node.properties
        }

    def _node_label(self, node: str) -> str:
        """An alias is a group of nodes (its number)"""
        return f"group {node}"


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
    imageassociations: list[ImageAssociation] = Field(default_factory=list)
    siteassociations: SiteAssociations | None = None
    profiles: dict[str, Profile] = Field(default_factory=dict)
    # experiment token, for the gateways streaming the measures
    token: str | None = Field(default=None, repr=False)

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
