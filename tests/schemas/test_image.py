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
    normalize_image,
)
from app.schemas.node import AliasNodes, AliasProperties
from app.schemas.site_images import ArchiImages, YoctoImages, yocto_images
from app.services.experiment_service import _create_experiment_sites

ORIN = "node-custom-8.saclay.iot-lab.info"
NANO = "node-custom-7.saclay.iot-lab.info"
M3 = "m3-1.grenoble.iot-lab.info"
IMAGE = "docker.io/jdoe/orin-ros:1.0"
# a bare reference is read as oci:<reference>
OCI_IMAGE = f"oci:{IMAGE}"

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
        assert assoc.imagename == OCI_IMAGE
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
        assert dumped["associations"]["image"] == [
            {"imagename": OCI_IMAGE, "nodes": [ORIN]}
        ]

    def test_none(self):
        exp = PhysicalNodesExperiment(name="t", duration=60, nodes=[ORIN])
        assert exp.get_image_associations() == []
        exp.check_image_associations({ORIN})

    def test_invalid_name(self):
        exp = _physical(ImageAssociation(imagename="Bad Image", nodes=[ORIN]))
        with pytest.raises(ValueError, match="Invalid image .Bad"):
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
        with pytest.raises(ValueError, match="Invalid image .Bad"):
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
        assert assoc.imagename == OCI_IMAGE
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
        assert saclay.imagename == OCI_IMAGE
        assert saclay.nodes == [ORIN]
        assert sites["grenoble"].imageassociations[0].nodes == [M3]

    def test_site_json(self):
        exp_site = ExperimentSite(
            owner="jdoe",
            nodes={ORIN},
            imageassociations=[ImageAssociation(imagename=IMAGE, nodes=[ORIN])],
        )
        data = json.loads(exp_site.model_dump_json())
        assert data["imageassociations"] == [{"imagename": OCI_IMAGE, "nodes": [ORIN]}]

    def test_no_image(self):
        exp = PhysicalNodesExperiment(name="t", duration=60, nodes=[ORIN])
        sites = _create_experiment_sites(exp, "jdoe", {ORIN: {"site": "saclay"}})
        assert sites["saclay"].imageassociations == []


def test_submit_portal_imageassociations_reach_sites() -> None:
    """A top-level imageassociations (API clients; no released portal sends
    it) reaches the sites"""
    a8 = "a8-1.grenoble.iot-lab.info"
    data = {
        "duration": 20,
        "type": "physical",
        "nodes": [a8],
        "imageassociations": [{"imagename": "docker.io/a/b:1", "nodes": [a8]}],
    }
    exp = PhysicalNodesExperiment.model_validate(data)
    sites = _create_experiment_sites(exp, "jdoe", {a8: {"site": "grenoble"}})
    [assoc] = sites["grenoble"].imageassociations
    assert assoc.imagename == "oci:docker.io/a/b:1"


def test_portal_imageassociations_merged_with_associations() -> None:
    a8 = "a8-1.grenoble.iot-lab.info"
    a8_2 = "a8-2.grenoble.iot-lab.info"
    exp = PhysicalNodesExperiment.model_validate(
        {
            "duration": 20,
            "type": "physical",
            "nodes": [a8, a8_2],
            "associations": {"image": [{"imagename": "oci", "nodes": [a8_2]}]},
            "imageassociations": [{"imagename": "yocto:dunfell", "nodes": [a8]}],
        }
    )
    images = {ia.imagename: ia.nodes for ia in exp.get_image_associations()}
    assert images == {"oci": [a8_2], "yocto:dunfell": [a8]}
    assert "imageassociations" not in exp.model_dump()


def test_bare_reference_read_as_oci() -> None:
    assoc = ImageAssociation(imagename="docker.io/a/b:1", nodes=[])
    assert assoc.imagename == "oci:docker.io/a/b:1"


def test_image_values() -> None:
    for value in ("yocto:walnascar", "oci", "oci:docker.io/a/b:1", "default"):
        assert normalize_image(value) == value
    for value in ("yocto:", "yocto:Walnascar", "oci:Bad/Ref", "oci:", "", "a b"):
        with pytest.raises(ValueError, match="expected yocto:<distro>, oci or oci:"):
            normalize_image(value)
    with pytest.raises(ValueError):
        normalize_image("oci:" + "a" * 256)


def test_invalid_image_kept_then_refused() -> None:
    assoc = ImageAssociation(imagename="yocto:Bad", nodes=[ORIN])
    assert assoc.imagename == "yocto:Bad"
    assert not assoc.check_image_name()
    exp = _physical(assoc)
    with pytest.raises(ValueError, match="Invalid image 'yocto:Bad', expected"):
        exp.check_image_associations({ORIN, NANO})


A8 = "a8-1.grenoble.iot-lab.info"
RPI3 = "node-rpi3-1.grenoble.iot-lab.info"
PROPS = {
    A8: {"archi": "a8:at86rf231", "site": "grenoble"},
    RPI3: {"archi": "rpi3:at86rf233", "site": "grenoble"},
    M3: {"archi": "m3:at86rf231", "site": "grenoble"},
    ORIN: {"archi": "jetson-orin:ampere", "site": "saclay"},
}
OFFERS = {
    "grenoble": {
        "a8": ArchiImages(
            default="yocto:walnascar", yocto=["walnascar", "dunfell"], oci=True
        ),
        "rpi3": ArchiImages(
            default="yocto:dunfell", yocto=["dunfell", "walnascar"], oci=False
        ),
    },
    "saclay": {"jetson-orin": ArchiImages(default="oci", yocto=[], oci=True)},
}


def _exp(image: str, node: str) -> PhysicalNodesExperiment:
    return PhysicalNodesExperiment(
        duration=20,
        nodes=[node],
        associations=Associations(
            image=[ImageAssociation(imagename=image, nodes=[node])]
        ),
    )


def test_check_image_not_offered() -> None:
    exp = _exp("yocto:kirkstone", A8)
    with pytest.raises(ValueError) as exc:
        exp.check_image_offers(PROPS, OFFERS)
    assert str(exc.value) == (
        f"{A8}: image yocto:kirkstone not offered on grenoble for a8 nodes "
        "(offered: yocto:dunfell, yocto:walnascar, oci, oci:<reference>)"
    )


def test_check_image_oci_not_offered_on_rpi3() -> None:
    for image in ("oci", "oci:docker.io/a/b:1", "docker.io/a/b:1"):
        with pytest.raises(ValueError, match="not offered on grenoble for rpi3"):
            _exp(image, RPI3).check_image_offers(PROPS, OFFERS)


@pytest.mark.parametrize(
    ("image", "node"),
    [
        ("yocto:dunfell", A8),
        ("oci", A8),
        ("docker.io/a/b:1", A8),
        ("yocto:walnascar", RPI3),
        ("oci:docker.io/a/b:1", ORIN),
        ("oci", ORIN),
        ("default", RPI3),
        # a type without offer boots an image of the user as before, if its
        # site manager can
        ("oci:docker.io/a/b:1", M3),
    ],
)
def test_check_image_offered(image: str, node: str) -> None:
    _exp(image, node).check_image_offers(PROPS, OFFERS)


@pytest.mark.parametrize(
    ("image", "node", "offered"),
    [
        ("yocto:walnascar", ORIN, "oci, oci:<reference>"),
        ("yocto:walnascar", M3, "none"),
        ("oci", M3, "none"),
    ],
)
def test_check_image_refused(image: str, node: str, offered: str) -> None:
    with pytest.raises(ValueError, match=f"[(]offered: {offered}[)]"):
        _exp(image, node).check_image_offers(PROPS, OFFERS)


def test_check_image_offers_alias() -> None:
    exp = AliasNodesExperiment(
        duration=20,
        nodes=[
            AliasNodes(
                alias="1",
                nbnodes=2,
                properties=AliasProperties(archi="rpi3:at86rf233", site="grenoble"),
            )
        ],
        associations=Associations(
            image=[ImageAssociation(imagename="oci", nodes=["1"])]
        ),
    )
    assert exp.get_image_sites({}) == {"grenoble"}
    with pytest.raises(ValueError, match="1: image oci not offered on grenoble"):
        exp.check_image_offers({}, OFFERS)


def test_image_sites_of_the_choices_only() -> None:
    exp = PhysicalNodesExperiment(
        duration=20,
        nodes=[A8, ORIN],
        associations=Associations(
            image=[ImageAssociation(imagename="default", nodes=[ORIN])]
        ),
    )
    assert exp.get_image_sites(PROPS) == set()
    assert _exp("oci", ORIN).get_image_sites(PROPS) == {"saclay"}


def test_yocto_images() -> None:
    offers = dict(OFFERS["grenoble"], **OFFERS["saclay"])
    offers["rpi4"] = ArchiImages(default="oci", yocto=["walnascar"], oci=True)
    assert yocto_images(offers) == {
        "a8": YoctoImages(distros=["dunfell", "walnascar"], default="walnascar"),
        "rpi3": YoctoImages(distros=["dunfell", "walnascar"], default="dunfell"),
        "rpi4": YoctoImages(distros=["walnascar"], default=None),
    }
