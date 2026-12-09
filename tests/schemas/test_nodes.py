# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for nodes schemas.

Range string, NodesArchi, NodesSite, NodesSites, AliasNodes.
"""

import pytest

from app.schemas.node import AliasNodes, AliasProperties
from app.schemas.nodes import NodesSites, _node_ids_to_range_string


class TestNodeIdsToRangeString:
    def test_empty(self):
        assert _node_ids_to_range_string([]) == ""

    def test_single(self):
        assert _node_ids_to_range_string([5]) == "5"

    def test_contiguous(self):
        assert _node_ids_to_range_string([1, 2, 3]) == "1-3"

    def test_non_contiguous(self):
        assert _node_ids_to_range_string([1, 3, 5]) == "1+3+5"

    def test_mixed(self):
        assert _node_ids_to_range_string([1, 2, 3, 5]) == "1-3+5"


class TestNodesArchi:
    def _resources(self):
        from app.schemas.oar import Resource

        return [
            Resource(network_address="m3-1.grenoble.iot-lab.info", state="Alive"),
            Resource(network_address="m3-2.grenoble.iot-lab.info", state="Alive"),
            Resource(network_address="m3-3.grenoble.iot-lab.info", state="Busy"),
        ]

    def test_groups_by_state(self):
        from app.schemas.nodes import NodesArchi

        na = NodesArchi.from_resources("m3", self._resources())
        states = {s.state: s.ids for s in na.states}
        assert "Alive" in states
        assert "Busy" in states

    def test_contiguous_ids_compressed(self):
        from app.schemas.nodes import NodesArchi

        na = NodesArchi.from_resources("m3", self._resources())
        alive = next(s for s in na.states if s.state == "Alive")
        assert alive.ids == "1-2"

    def test_invalid_address_skipped(self):
        from app.schemas.nodes import NodesArchi
        from app.schemas.oar import Resource

        resources = [
            Resource(network_address="m3-bad.grenoble.iot-lab.info", state="Alive")
        ]
        na = NodesArchi.from_resources("m3", resources)
        assert na.states == []

    def test_missing_state_skipped(self):
        from app.schemas.nodes import NodesArchi
        from app.schemas.oar import Resource

        resources = [Resource(network_address="m3-1.grenoble.iot-lab.info")]
        na = NodesArchi.from_resources("m3", resources)
        assert na.states == []


class TestNodesSite:
    def _resources(self):
        from app.schemas.oar import Resource

        return [
            Resource(
                network_address="m3-1.grenoble.iot-lab.info",
                archi="m3:at86rf231",
                state="Alive",
            ),
            Resource(
                network_address="a8-1.grenoble.iot-lab.info",
                archi="a8:at86rf231",
                state="Alive",
            ),
        ]

    def test_groups_by_archi(self):
        from app.schemas.nodes import NodesSite

        ns = NodesSite.from_resources("grenoble", self._resources())
        archi_names = {a.archi for a in ns.archis}
        assert "m3:at86rf231" in archi_names
        assert "a8:at86rf231" in archi_names

    def test_resource_without_archi_skipped(self):
        from app.schemas.nodes import NodesSite
        from app.schemas.oar import Resource

        resources = [
            Resource(network_address="m3-1.grenoble.iot-lab.info", state="Alive")
        ]
        ns = NodesSite.from_resources("grenoble", resources)
        assert ns.archis == []


class TestNodesSites:
    def test_groups_by_site(self):
        from app.schemas.oar import Resource

        resources = [
            Resource(
                network_address="m3-1.grenoble.iot-lab.info",
                archi="m3:at86rf231",
                state="Alive",
                site="grenoble",
            ),
            Resource(
                network_address="m3-1.paris.iot-lab.info",
                archi="m3:at86rf231",
                state="Alive",
                site="paris",
            ),
        ]
        ns = NodesSites.from_resources(resources)
        site_names = {s.site for s in ns.items}
        assert "grenoble" in site_names
        assert "paris" in site_names

    def test_resource_without_site_skipped(self):
        from app.schemas.oar import Resource

        resources = [
            Resource(
                network_address="m3-1.grenoble.iot-lab.info",
                archi="m3:at86rf231",
                state="Alive",
            )
        ]
        ns = NodesSites.from_resources(resources)
        assert ns.items == []


class TestAliasNodesHelpers:
    def test_get_alias_properties_full(self):
        node = AliasNodes(
            alias="1",
            nbnodes=1,
            properties=AliasProperties(
                archi="m3:at86rf231", site="grenoble", mobile=True
            ),
        )
        props = node.get_alias_properties()
        assert props["site"] == "grenoble"
        assert props["mobile"] == "1"

    def test_get_alias_properties_no_properties(self):
        node = AliasNodes(alias="1", nbnodes=1)
        assert node.get_alias_properties() == {}

    def test_get_nodes_string_no_clustersize(self):
        node = AliasNodes(
            alias="1",
            nbnodes=2,
            properties=AliasProperties(
                archi="m3:at86rf231", site="grenoble", mobile=False
            ),
        )
        s = node.get_nodes_string()
        assert "nodes=2" in s
        assert "cluster" not in s

    def test_get_nodes_string_with_clustersize(self):
        node = AliasNodes(
            alias="1",
            nbnodes=2,
            properties=AliasProperties(
                archi="m3:at86rf231", site="grenoble", mobile=False
            ),
        )
        s = node.get_nodes_string(clustersize=8)
        assert "cluster_8=1" in s

    def test_get_nodes_string_no_properties(self):
        node = AliasNodes(alias="1", nbnodes=1)
        s = node.get_nodes_string()
        assert "nodes=1" in s


class TestAliasPropertiesArchi:
    def test_valid_archi_string(self):
        from app.schemas.common import ArchiRadio

        p = AliasProperties(archi="m3:at86rf231", site="grenoble")
        assert p.archi == ArchiRadio.m3_at86rf231

    def test_valid_archi_samr21(self):
        from app.schemas.common import ArchiRadio

        p = AliasProperties(archi="samr21:at86rf233", site="grenoble")
        assert p.archi == ArchiRadio.samr21_at86rf233

    def test_valid_archi_linux_nodes(self):
        for archi in (
            "jetson-orin:ampere",
            "jetson-nano:maxwell",
            "node-rpi3:at86rf233",
            "zigduino:atmega128rfa1_rn2483",
        ):
            p = AliasProperties(archi=archi, site="saclay")
            assert p.archi == archi

    def test_unknown_archi_is_left_to_oar(self):
        p = AliasProperties(archi="wsn430:cc1101", site="grenoble")
        assert p.archi == "wsn430:cc1101"

    def test_valid_archi_without_radio(self):
        for archi in ("openmoteb", "esp32-c6c1", "walt"):
            p = AliasProperties(archi=archi, site="strasbourg")
            assert p.archi == archi

    def test_invalid_archi_format(self):
        for archi in (
            "",
            "m3:",
            ":at86rf231",
            "M3:at86rf231",
            "m3:a:b",
            "a8 :x",
            "m3.x:y",
        ):
            with pytest.raises(ValueError):
                AliasProperties(archi=archi, site="grenoble")

    def test_invalid_archi_oar_injection(self):
        with pytest.raises(ValueError):
            AliasProperties(archi="m3:x' OR '1'='1", site="grenoble")

    def test_archi_none_is_ok(self):
        p = AliasProperties(site="grenoble")
        assert p.archi is None


class TestAliasNodesWithoutMobile:
    def test_alias_properties_omit_mobile(self):
        node = AliasNodes(
            alias="1",
            nbnodes=2,
            properties=AliasProperties(archi="m3:at86rf231", site="grenoble"),
        )
        props = node.get_alias_properties()
        assert props == {"site": "grenoble", "archi": "m3:at86rf231"}

    def test_nodes_string_omits_mobile(self):
        node = AliasNodes(
            alias="1",
            nbnodes=2,
            properties=AliasProperties(archi="m3:at86rf231", site="grenoble"),
        )
        s = node.get_nodes_string()
        assert s == "{site='grenoble' AND archi='m3:at86rf231'}/nodes=2"

    def test_nodes_string_keeps_mobile_when_given(self):
        node = AliasNodes(
            alias="1",
            nbnodes=1,
            properties=AliasProperties(
                archi="m3:at86rf231", site="grenoble", mobile=False
            ),
        )
        assert "mobile='0'" in node.get_nodes_string()
