# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for experiment schemas."""

import pytest

from app.schemas.experiment import (
    AliasNodesExperiment,
    FirmwareAssociation,
    PhysicalNodesExperiment,
    ProfileAssociation,
    ScriptAssociation,
    SiteAssociations,
)
from app.schemas.node import AliasNodes, AliasProperties


class TestPhysicalExperiment:
    def test_check_base_valid(self):
        PhysicalNodesExperiment(
            name="test", duration=60, nodes=["m3-1.grenoble.iot-lab.info"]
        ).check_base()

    def test_check_base_zero_duration(self):
        with pytest.raises(ValueError, match="duration"):
            PhysicalNodesExperiment(
                name="test", duration=0, nodes=["m3-1.grenoble.iot-lab.info"]
            ).check_base()

    def test_check_base_no_duration(self):
        with pytest.raises(ValueError, match="duration"):
            PhysicalNodesExperiment(
                name="test", nodes=["m3-1.grenoble.iot-lab.info"]
            ).check_base()

    def test_check_base_invalid_name(self):
        with pytest.raises(ValueError, match="name"):
            PhysicalNodesExperiment(name="bad name!", duration=60).check_base()

    def test_check_base_none_name_ok(self):
        PhysicalNodesExperiment(duration=60).check_base()

    def test_get_firmware_names(self):
        exp = PhysicalNodesExperiment(
            name="test",
            duration=60,
            nodes=["m3-1.grenoble.iot-lab.info"],
            firmwareassociations=[
                FirmwareAssociation(
                    firmwarename="fw.elf", nodes=["m3-1.grenoble.iot-lab.info"]
                )
            ],
        )
        assert "fw.elf" in exp.get_firmware_names()

    def test_get_firmware_names_empty(self):
        exp = PhysicalNodesExperiment(name="test", duration=60)
        assert exp.get_firmware_names() == set()

    def test_get_script_names(self):
        exp = PhysicalNodesExperiment(
            name="test",
            duration=60,
            siteassociations=SiteAssociations(
                script=[ScriptAssociation(scriptname="run.sh")]
            ),
        )
        assert "run.sh" in exp.get_script_names()

    def test_check_nodes_valid(self):
        exp = PhysicalNodesExperiment(
            name="test",
            duration=60,
            nodes=["m3-1.grenoble.iot-lab.info"],
        )
        props = {"m3-1.grenoble.iot-lab.info": {"site": "grenoble"}}
        result = exp.check_nodes(props)
        assert "m3-1.grenoble.iot-lab.info" in result

    def test_check_nodes_unknown_node(self):
        exp = PhysicalNodesExperiment(
            name="test",
            duration=60,
            nodes=["m3-999.grenoble.iot-lab.info"],
        )
        with pytest.raises(ValueError, match="Invalid experiment nodes"):
            exp.check_nodes({})

    def test_check_experiment_firmware_on_a8_rejected(self):
        node = "a8-1.grenoble.iot-lab.info"
        exp = PhysicalNodesExperiment(
            name="t",
            duration=60,
            nodes=[node],
            firmwareassociations=[
                FirmwareAssociation(firmwarename="fw.elf", nodes=[node])
            ],
        )
        props = {node: {"site": "grenoble", "archi": "a8:at86rf231"}}
        with pytest.raises(ValueError, match="not available for"):
            exp.check_experiment(props, {"fw.elf": "ELF"}, {})

    def test_check_experiment_node_associated_with_several_firmwares(self):
        node = "m3-1.grenoble.iot-lab.info"
        exp = PhysicalNodesExperiment(
            name="t",
            duration=60,
            nodes=[node],
            firmwareassociations=[
                FirmwareAssociation(firmwarename="a.elf", nodes=[node]),
                FirmwareAssociation(firmwarename="b.elf", nodes=[node]),
            ],
        )
        props = {node: {"site": "grenoble", "archi": "m3:at86rf231"}}
        with pytest.raises(ValueError, match="several firmwares"):
            exp.check_experiment(props, {"a.elf": "ELF", "b.elf": "ELF"}, {})

    def test_check_experiment_unknown_profile_rejected(self):
        node = "m3-1.grenoble.iot-lab.info"
        exp = PhysicalNodesExperiment(
            name="t",
            duration=60,
            nodes=[node],
            profileassociations=[
                ProfileAssociation(profilename="myprofile", nodes=[node])
            ],
        )
        props = {node: {"site": "grenoble", "archi": "m3:at86rf231"}}
        with pytest.raises(ValueError, match="doesn't exist"):
            exp.check_experiment(props, {}, {})


class TestAliasExperiment:
    def _make_alias_exp(self) -> AliasNodesExperiment:
        return AliasNodesExperiment(
            name="test",
            duration=60,
            nodes=[
                AliasNodes(
                    alias="1",
                    nbnodes=1,
                    properties=AliasProperties(
                        archi="m3:at86rf231", site="grenoble", mobile=False
                    ),
                )
            ],
        )

    def test_get_physical_experiment(self):
        exp = self._make_alias_exp()
        node_props = [
            {
                "network_address": "m3-1.grenoble.iot-lab.info",
                "archi": "m3:at86rf231",
                "site": "grenoble",
                "mobile": "0",
            },
        ]
        phys = exp.get_physical_experiment(node_props)
        assert isinstance(phys, PhysicalNodesExperiment)
        assert "m3-1.grenoble.iot-lab.info" in (phys.nodes or [])

    def test_get_physical_experiment_preserves_duration(self):
        exp = self._make_alias_exp()
        phys = exp.get_physical_experiment(
            [
                {
                    "network_address": "m3-1.grenoble.iot-lab.info",
                    "archi": "m3:at86rf231",
                    "site": "grenoble",
                    "mobile": "0",
                },
            ]
        )
        assert phys.duration == 60

    def test_check_nodes_valid(self):
        exp = AliasNodesExperiment(
            name="test",
            duration=60,
            nodes=[
                AliasNodes(
                    alias="1",
                    nbnodes=1,
                    properties=AliasProperties(
                        archi="m3:at86rf231", site="grenoble", mobile=True
                    ),
                )
            ],
        )
        result = exp.check_nodes({})
        assert "1" in result

    def test_check_nodes_missing_properties(self):
        exp = AliasNodesExperiment(
            name="test",
            duration=60,
            nodes=[AliasNodes(alias="1", nbnodes=1)],
        )
        with pytest.raises(ValueError, match="Invalid experiment nodes"):
            exp.check_nodes({})


class TestSiteAssociations:
    def test_check_valid(self):
        sa = SiteAssociations(
            script=[ScriptAssociation(scriptname="run.sh", sites=["grenoble"])]
        )
        sa.check_site_associations({"grenoble", "paris"})

    def test_check_invalid_site(self):
        sa = SiteAssociations(
            script=[ScriptAssociation(scriptname="run.sh", sites=["lyon"])]
        )
        with pytest.raises(ValueError, match="lyon"):
            sa.check_site_associations({"grenoble", "paris"})

    def test_check_duplicate_site(self):
        sa = SiteAssociations(
            script=[
                ScriptAssociation(scriptname="run.sh", sites=["grenoble"]),
                ScriptAssociation(scriptname="run2.sh", sites=["grenoble"]),
            ]
        )
        with pytest.raises(ValueError, match="Only one script"):
            sa.check_site_associations({"grenoble"})

    def test_script_config_without_script_raises(self):
        from app.schemas.experiment import ScriptConfigAssociation

        sa = SiteAssociations(
            scriptconfig=[
                ScriptConfigAssociation(scriptconfigname="cfg.json", sites=["grenoble"])
            ]
        )
        with pytest.raises(ValueError, match="script configuration without a script"):
            sa.check_site_associations({"grenoble"})


class TestAssociationHelpers:
    def test_firmware_association_valid_name(self):
        assert FirmwareAssociation(firmwarename="fw.elf").check_firmware_name() is True

    def test_firmware_association_invalid_name(self):
        assert (
            FirmwareAssociation(firmwarename="bad name").check_firmware_name() is False
        )

    def test_firmware_association_none_name(self):
        assert FirmwareAssociation().check_firmware_name() is False

    def test_profile_association_valid_name(self):
        from app.schemas.experiment import ProfileAssociation

        assert ProfileAssociation(profilename="myprofile").check_profile_name() is True

    def test_profile_association_invalid_name(self):
        from app.schemas.experiment import ProfileAssociation

        assert ProfileAssociation(profilename="bad name!").check_profile_name() is False

    def test_script_association_valid_name(self):
        assert ScriptAssociation(scriptname="run.sh").check_script_name() is True

    def test_script_association_invalid_name(self):
        assert ScriptAssociation(scriptname="bad name").check_script_name() is False

    def test_script_get_sites_strips_domain(self):
        sa = ScriptAssociation(scriptname="run.sh", sites=["grenoble.iot-lab.info"])
        assert sa.get_script_sites() == {"grenoble"}

    def test_script_config_association_valid_name(self):
        from app.schemas.experiment import ScriptConfigAssociation

        assert (
            ScriptConfigAssociation(
                scriptconfigname="cfg.json"
            ).check_script_config_name()
            is True
        )

    def test_script_config_association_invalid_name(self):
        from app.schemas.experiment import ScriptConfigAssociation

        assert (
            ScriptConfigAssociation(
                scriptconfigname="bad name"
            ).check_script_config_name()
            is False
        )


class TestSiteAssociationsExtra:
    def test_invalid_script_name_raises(self):
        sa = SiteAssociations(script=[ScriptAssociation(scriptname="bad name")])
        with pytest.raises(ValueError, match="Invalid script name"):
            sa.check_site_associations({"grenoble"})

    def test_empty_sites_filled_from_exp_sites(self):
        sa = SiteAssociations(script=[ScriptAssociation(scriptname="run.sh")])
        sa.check_site_associations({"grenoble"})
        assert "grenoble" in sa.script[0].sites  # type: ignore[index]

    def test_empty_scriptconfig_sites_filled_from_exp_sites(self):
        from app.schemas.experiment import ScriptConfigAssociation

        sa = SiteAssociations(
            script=[ScriptAssociation(scriptname="run.sh", sites=["grenoble"])],
            scriptconfig=[ScriptConfigAssociation(scriptconfigname="cfg.json")],
        )
        sa.check_site_associations({"grenoble"})
        assert "grenoble" in sa.scriptconfig[0].sites  # type: ignore[index]

    def test_invalid_scriptconfig_name_raises(self):
        from app.schemas.experiment import ScriptConfigAssociation

        sa = SiteAssociations(
            script=[],
            scriptconfig=[ScriptConfigAssociation(scriptconfigname="bad name")],
        )
        with pytest.raises(ValueError, match="Invalid script config name"):
            sa.check_site_associations({"grenoble"})

    def test_invalid_scriptconfig_site_raises(self):
        from app.schemas.experiment import ScriptConfigAssociation

        sa = SiteAssociations(
            script=[ScriptAssociation(scriptname="run.sh", sites=["grenoble"])],
            scriptconfig=[
                ScriptConfigAssociation(
                    scriptconfigname="cfg.json", sites=["strasbourg"]
                )
            ],
        )
        with pytest.raises(ValueError, match="No Running experiment"):
            sa.check_site_associations({"grenoble"})

    def test_duplicate_scriptconfig_site_raises(self):
        from app.schemas.experiment import ScriptConfigAssociation

        sa = SiteAssociations(
            script=[ScriptAssociation(scriptname="run.sh", sites=["grenoble"])],
            scriptconfig=[
                ScriptConfigAssociation(
                    scriptconfigname="cfg.json", sites=["grenoble"]
                ),
                ScriptConfigAssociation(
                    scriptconfigname="cfg2.json", sites=["grenoble"]
                ),
            ],
        )
        with pytest.raises(ValueError, match="Only one script"):
            sa.check_site_associations({"grenoble"})


class TestFlashBinaryFirmware:
    def test_check_offset_positive(self):
        from app.schemas.experiment import FlashBinaryFirmware

        assert FlashBinaryFirmware(nodes=[], offset=128).check_offset() is True

    def test_check_offset_zero(self):
        from app.schemas.experiment import FlashBinaryFirmware

        assert FlashBinaryFirmware(nodes=[], offset=0).check_offset() is False

    def test_check_offset_default(self):
        from app.schemas.experiment import FlashBinaryFirmware

        assert FlashBinaryFirmware().check_offset() is False


class TestPhysicalExperimentHelpers:
    def test_get_nodes_string(self):
        exp = PhysicalNodesExperiment(
            name="test",
            duration=60,
            nodes=["m3-1.grenoble.iot-lab.info"],
        )
        s = exp.get_nodes_string()
        assert "m3-1.grenoble.iot-lab.info" in s
        assert "nodes=1" in s

    def test_get_nodes_string_empty(self):
        exp = PhysicalNodesExperiment(name="test", duration=60)
        assert exp.get_nodes_string() == ""

    def test_check_nodes_no_nodes_raises(self):
        exp = PhysicalNodesExperiment(name="test", duration=60)
        with pytest.raises(ValueError, match="Invalid experiment nodes"):
            exp.check_nodes({})

    def test_get_sites(self):
        exp = PhysicalNodesExperiment(
            name="test",
            duration=60,
            nodes=["m3-1.grenoble.iot-lab.info"],
        )
        props = {"m3-1.grenoble.iot-lab.info": {"site": "grenoble"}}
        assert exp.get_sites(props) == {"grenoble"}

    def test_get_profile_names(self):
        from app.schemas.experiment import ProfileAssociation

        exp = PhysicalNodesExperiment(
            name="test",
            duration=60,
            profileassociations=[ProfileAssociation(profilename="p1")],
        )
        assert "p1" in exp.get_profile_names()

    def test_get_profile_names_empty(self):
        exp = PhysicalNodesExperiment(name="test", duration=60)
        assert exp.get_profile_names() == set()

    def test_get_script_config_names(self):
        from app.schemas.experiment import ScriptConfigAssociation

        exp = PhysicalNodesExperiment(
            name="test",
            duration=60,
            siteassociations=SiteAssociations(
                scriptconfig=[ScriptConfigAssociation(scriptconfigname="cfg.json")]
            ),
        )
        assert "cfg.json" in exp.get_script_config_names()

    def test_get_script_config_names_empty(self):
        exp = PhysicalNodesExperiment(name="test", duration=60)
        assert exp.get_script_config_names() == set()


class TestAliasExperimentExtra:
    def _node(self, alias="1", nbnodes=1, mobile=True):
        return AliasNodes(
            alias=alias,
            nbnodes=nbnodes,
            properties=AliasProperties(
                archi="m3:at86rf231", site="grenoble", mobile=mobile
            ),
        )

    def test_check_nodes_no_nodes_raises(self):
        exp = AliasNodesExperiment(name="test", duration=60, nodes=[])
        with pytest.raises(ValueError, match="Invalid experiment nodes"):
            exp.check_nodes({})

    def test_check_nodes_zero_nbnodes_raises(self):
        exp = AliasNodesExperiment(
            name="test",
            duration=60,
            nodes=[self._node(nbnodes=0)],
        )
        with pytest.raises(ValueError, match="positive"):
            exp.check_nodes({})

    def test_check_nodes_duplicate_alias_raises(self):
        exp = AliasNodesExperiment(
            name="test",
            duration=60,
            nodes=[self._node(alias="1"), self._node(alias="1")],
        )
        with pytest.raises(ValueError, match="same alias"):
            exp.check_nodes({})

    def test_check_nodes_mobile_false_accepted(self):
        exp = AliasNodesExperiment(
            name="test",
            duration=60,
            nodes=[self._node(mobile=False)],
        )
        assert exp.check_nodes({}) == {"1"}

    def test_check_nodes_mobile_optional(self):
        exp = AliasNodesExperiment(
            name="test",
            duration=60,
            nodes=[self._node(mobile=None)],
        )
        assert exp.check_nodes({}) == {"1"}

    def test_check_nodes_missing_site_raises(self):
        node = AliasNodes(
            alias="1",
            nbnodes=1,
            properties=AliasProperties(archi="m3:at86rf231"),
        )
        exp = AliasNodesExperiment(name="test", duration=60, nodes=[node])
        with pytest.raises(ValueError, match="archi and site are mandatory"):
            exp.check_nodes({})

    def test_get_nodes_string_with_cluster(self):
        exp = AliasNodesExperiment(
            name="test",
            duration=60,
            nodes=[self._node(alias="1")],
        )
        s = exp.get_nodes_string(cluster_sizes={"1": 4})
        assert "cluster_4" in s

    def test_get_sites(self):
        exp = AliasNodesExperiment(
            name="test",
            duration=60,
            nodes=[self._node()],
        )
        assert exp.get_sites({}) == {"grenoble"}

    def test_get_physical_experiment_resolves_firmware_associations(self):
        exp = AliasNodesExperiment(
            name="test",
            duration=60,
            nodes=[self._node(alias="1")],
            firmwareassociations=[
                FirmwareAssociation(firmwarename="fw.elf", nodes=["1"])
            ],
        )
        props = [
            {
                "network_address": "m3-1.grenoble.iot-lab.info",
                "archi": "m3:at86rf231",
                "site": "grenoble",
                "mobile": "1",
            }
        ]
        phys = exp.get_physical_experiment(props)
        assert phys.firmwareassociations is not None
        assert phys.firmwareassociations[0].firmwarename == "fw.elf"

    def test_get_physical_experiment_resolves_profile_associations(self):
        from app.schemas.experiment import ProfileAssociation

        exp = AliasNodesExperiment(
            name="test",
            duration=60,
            nodes=[self._node(alias="1")],
            profileassociations=[ProfileAssociation(profilename="p1", nodes=["1"])],
        )
        props = [
            {
                "network_address": "m3-1.grenoble.iot-lab.info",
                "archi": "m3:at86rf231",
                "site": "grenoble",
                "mobile": "1",
            }
        ]
        phys = exp.get_physical_experiment(props)
        assert phys.profileassociations is not None
        assert phys.profileassociations[0].profilename == "p1"


class TestExperimentSite:
    def test_get_firmware_names(self):
        from app.schemas.experiment import ExperimentSite

        es = ExperimentSite(
            firmwareassociations=[FirmwareAssociation(firmwarename="fw.elf")]
        )
        assert "fw.elf" in es.get_firmware_names()

    def test_get_script_names(self):
        from app.schemas.experiment import ExperimentSite

        es = ExperimentSite(
            siteassociations=SiteAssociations(
                script=[ScriptAssociation(scriptname="run.sh")]
            )
        )
        assert "run.sh" in es.get_script_names()

    def test_get_script_names_empty(self):
        from app.schemas.experiment import ExperimentSite

        assert ExperimentSite().get_script_names() == set()

    def test_get_script_names_no_script_in_siteassociations(self):
        from app.schemas.experiment import ExperimentSite

        es = ExperimentSite(siteassociations=SiteAssociations())
        assert es.get_script_names() == set()

    def test_get_script_config_names(self):
        from app.schemas.experiment import ExperimentSite, ScriptConfigAssociation

        es = ExperimentSite(
            siteassociations=SiteAssociations(
                scriptconfig=[ScriptConfigAssociation(scriptconfigname="cfg.json")]
            )
        )
        assert "cfg.json" in es.get_script_config_names()

    def test_get_script_config_names_empty(self):
        from app.schemas.experiment import ExperimentSite

        assert ExperimentSite().get_script_config_names() == set()


class TestClientPayloadCoercion:
    """The webportal and the CLI send aliases as integers and the reservation
    as epoch seconds; the Java service accepted both."""

    def test_alias_experiment_from_portal_payload(self):
        from app.schemas.experiment import AliasNodesExperiment

        exp = AliasNodesExperiment.model_validate(
            {
                "type": "alias",
                "duration": 20,
                "reservation": 1789475940,
                "nodes": [
                    {
                        "alias": 1,
                        "nbnodes": 2,
                        "properties": {"archi": "m3:at86rf231", "site": "grenoble"},
                    }
                ],
                "firmwareassociations": [{"firmwarename": "fw.elf", "nodes": [1]}],
                "profileassociations": [{"profilename": "p", "nodes": [1]}],
            }
        )
        assert exp.reservation == 1789475940
        assert exp.nodes is not None and exp.nodes[0].alias == "1"
        assert exp.firmwareassociations is not None
        assert exp.firmwareassociations[0].nodes == ["1"]
        assert exp.profileassociations is not None
        assert exp.profileassociations[0].nodes == ["1"]

    def test_physical_node_names_unchanged(self):
        from app.schemas.experiment import PhysicalNodesExperiment

        exp = PhysicalNodesExperiment.model_validate(
            {"type": "physical", "duration": 5, "nodes": ["m3-1.grenoble.iot-lab.info"]}
        )
        assert exp.nodes == ["m3-1.grenoble.iot-lab.info"]
        assert exp.reservation is None
