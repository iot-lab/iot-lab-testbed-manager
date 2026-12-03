# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for the image associations of the experiments (open Linux images
of the users)."""

import json

import pytest

from app.schemas.experiment import (
    AliasNodesExperiment,
    Associations,
    ExperimentSite,
    ImageAssociation,
    PhysicalNodesExperiment,
)
from app.schemas.node import AliasNodes, AliasProperties
from app.services.experiment_service import _create_experiment_sites

ORIN = "node-custom-8.saclay.iot-lab.info"
NANO = "node-custom-7.saclay.iot-lab.info"
M3 = "m3-1.grenoble.iot-lab.info"
IMAGE = "docker.io/jdoe/orin-ros:1.0"

# iotlab-experiment submit -l saclay,custom,8,image=docker.io/jdoe/orin-ros:1.0 -p
CLI_JSON = {
    "duration": 20,
    "name": "test",
    "type": "physical",
    "nodes": [ORIN],
    "associations": {"image": [{"imagename": IMAGE, "nodes": [ORIN]}]},
}


def _physical(*assocs: ImageAssociation, nodes=(ORIN, NANO)) -> PhysicalNodesExperiment:
    return PhysicalNodesExperiment(
        name="t",
        duration=60,
        nodes=list(nodes),
        associations=Associations(image=list(assocs)),
    )


class TestImageName:
    @pytest.mark.parametrize(
        "name",
        [
            IMAGE,
            "jdoe/image",
            "ghcr.io/jdoe/image:latest",
            "localhost:5000/image:v1",
            "jdoe/image@sha256:" + "a" * 64,
        ],
    )
    def test_valid(self, name):
        assert ImageAssociation(imagename=name).check_image_name()

    @pytest.mark.parametrize(
        "name",
        [None, "", "JDoe/image", "jdoe/image:1; reboot", "--help", "a/" * 200 + "b"],
    )
    def test_invalid(self, name):
        assert not ImageAssociation(imagename=name).check_image_name()


class TestImageAssociations:
    def test_cli_json(self):
        exp = PhysicalNodesExperiment.model_validate(CLI_JSON)
        [assoc] = exp.get_image_associations()
        assert assoc.imagename == IMAGE
        assert assoc.nodes == [ORIN]
        exp.check_image_associations({ORIN})

    def test_other_associations_kept(self):
        data = dict(CLI_JSON)
        data["associations"] = dict(
            CLI_JSON["associations"],
            mobility=[{"mobilityname": "JHall", "nodes": [ORIN]}],
        )
        exp = PhysicalNodesExperiment.model_validate(data)
        dumped = json.loads(exp.model_dump_json(exclude_none=True))
        assert dumped["associations"]["mobility"] == data["associations"]["mobility"]
        assert dumped["associations"]["image"] == CLI_JSON["associations"]["image"]

    def test_none(self):
        exp = PhysicalNodesExperiment(name="t", duration=60, nodes=[ORIN])
        assert exp.get_image_associations() == []
        exp.check_image_associations({ORIN})

    def test_invalid_name(self):
        exp = _physical(ImageAssociation(imagename="Bad Image", nodes=[ORIN]))
        with pytest.raises(ValueError, match="Invalid image name"):
            exp.check_image_associations({ORIN, NANO})

    def test_node_not_in_experiment(self):
        exp = _physical(ImageAssociation(imagename=IMAGE, nodes=[M3]))
        with pytest.raises(ValueError, match="not present in experiment"):
            exp.check_image_associations({ORIN, NANO})

    def test_several_images(self):
        exp = _physical(
            ImageAssociation(imagename=IMAGE, nodes=[ORIN]),
            ImageAssociation(imagename="jdoe/other:1", nodes=[ORIN, NANO]),
        )
        with pytest.raises(ValueError, match="several images"):
            exp.check_image_associations({ORIN, NANO})

    def test_check_experiment(self):
        exp = _physical(ImageAssociation(imagename="Bad", nodes=[ORIN]))
        props = {
            ORIN: {"archi": "custom:jetson-orin", "site": "saclay"},
            NANO: {"archi": "custom:jetson-nano", "site": "saclay"},
        }
        with pytest.raises(ValueError, match="Invalid image name"):
            exp.check_experiment(props, {}, {})


class TestAliasImageAssociations:
    def test_resolved_to_physical_nodes(self):
        exp = AliasNodesExperiment(
            name="t",
            duration=60,
            nodes=[
                AliasNodes(
                    alias="1",
                    nbnodes=1,
                    properties=AliasProperties(archi="m3:at86rf231", site="grenoble"),
                )
            ],
            associations=Associations(
                image=[ImageAssociation(imagename=IMAGE, nodes=["1"])]
            ),
        )
        props = [
            {
                "network_address": M3,
                "archi": "m3:at86rf231",
                "site": "grenoble",
                "mobile": "0",
            }
        ]
        phys = exp.get_physical_experiment(props)
        [assoc] = phys.get_image_associations()
        assert assoc.imagename == IMAGE
        assert assoc.nodes == [M3]


class TestSiteImageAssociations:
    def test_split_by_site(self):
        exp = _physical(
            ImageAssociation(imagename=IMAGE, nodes=[ORIN, M3]), nodes=(ORIN, NANO, M3)
        )
        nodes_by_na = {
            ORIN: {"site": "saclay"},
            NANO: {"site": "saclay"},
            M3: {"site": "grenoble"},
        }
        sites = _create_experiment_sites(exp, "jdoe", nodes_by_na)
        [saclay] = sites["saclay"].imageassociations
        assert saclay.imagename == IMAGE
        assert saclay.nodes == [ORIN]
        assert sites["grenoble"].imageassociations[0].nodes == [M3]

    def test_site_json(self):
        exp_site = ExperimentSite(
            owner="jdoe",
            nodes={ORIN},
            imageassociations=[ImageAssociation(imagename=IMAGE, nodes=[ORIN])],
        )
        data = json.loads(exp_site.model_dump_json())
        assert data["imageassociations"] == [{"imagename": IMAGE, "nodes": [ORIN]}]

    def test_no_image(self):
        exp = PhysicalNodesExperiment(name="t", duration=60, nodes=[ORIN])
        sites = _create_experiment_sites(exp, "jdoe", {ORIN: {"site": "saclay"}})
        assert sites["saclay"].imageassociations == []
