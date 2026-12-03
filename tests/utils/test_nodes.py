# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for node utility functions."""

import json

from app.utils.nodes import (
    get_archi,
    get_node_id,
    get_site,
    nodes_by_result,
    nodes_by_site,
    nodes_id_by_archi,
    nodes_request_by_site,
    nodes_update_request_by_site,
)


class TestGetSite:
    def test_grenoble(self):
        assert get_site("m3-1.grenoble.iot-lab.info") == "grenoble"

    def test_paris(self):
        assert get_site("a8-2.paris.iot-lab.info") == "paris"

    def test_strasbourg(self):
        assert get_site("custom-10.strasbourg.iot-lab.info") == "strasbourg"


class TestGetArchi:
    def test_m3(self):
        assert get_archi("m3-1.grenoble.iot-lab.info") == "m3"

    def test_a8(self):
        assert get_archi("a8-5.paris.iot-lab.info") == "a8"


class TestGetNodeId:
    def test_single_digit(self):
        assert get_node_id("m3-1.grenoble.iot-lab.info") == 1

    def test_multi_digit(self):
        assert get_node_id("m3-42.grenoble.iot-lab.info") == 42

    def test_non_numeric_suffix_returns_zero(self):
        assert get_node_id("m3-abc.grenoble.iot-lab.info") == 0

    def test_empty_string_returns_zero(self):
        assert get_node_id("") == 0

    def test_no_dash_returns_zero(self):
        assert get_node_id("m3.grenoble.iot-lab.info") == 0


class TestNodesBySite:
    def test_single_site(self):
        nodes = ["m3-1.grenoble.iot-lab.info", "m3-2.grenoble.iot-lab.info"]
        result = nodes_by_site(nodes)
        assert set(result.keys()) == {"grenoble"}
        assert set(result["grenoble"]) == set(nodes)

    def test_multiple_sites(self):
        nodes = ["m3-1.grenoble.iot-lab.info", "a8-1.paris.iot-lab.info"]
        result = nodes_by_site(nodes)
        assert set(result.keys()) == {"grenoble", "paris"}

    def test_empty(self):
        assert nodes_by_site([]) == {}


class TestNodesRequestBySite:
    def test_json_encoded(self):
        nodes = ["m3-1.grenoble.iot-lab.info", "m3-2.grenoble.iot-lab.info"]
        result = nodes_request_by_site(nodes)
        assert "grenoble" in result
        parsed = json.loads(result["grenoble"])
        assert set(parsed) == set(nodes)


class TestNodesUpdateRequestBySite:
    def test_includes_update_json(self):
        nodes = ["m3-1.grenoble.iot-lab.info"]
        result = nodes_update_request_by_site(nodes, '{"key":"value"}')
        assert "grenoble" in result
        body = json.loads(result["grenoble"])
        assert "nodes" in body
        assert "update" in body


class TestNodesIdByArchi:
    def test_single_archi(self):
        nodes = ["m3-1.grenoble.iot-lab.info", "m3-2.grenoble.iot-lab.info"]
        result = nodes_id_by_archi(nodes)
        assert "m3" in result
        assert set(result["m3"]) == {1, 2}

    def test_multiple_archi(self):
        nodes = ["m3-1.grenoble.iot-lab.info", "a8-3.paris.iot-lab.info"]
        result = nodes_id_by_archi(nodes)
        assert result["m3"] == [1]
        assert result["a8"] == [3]


class TestNodesByResult:
    def test_outputs_become_sorted_node_lists(self):
        ret = {
            "0": {
                "m3-10.grenoble.iot-lab.info": "",
                "m3-2.grenoble.iot-lab.info": "",
                "a8-1.grenoble.iot-lab.info": "",
            },
            "1": {"m3-3.grenoble.iot-lab.info": "error"},
        }
        assert nodes_by_result(ret) == {
            "0": [
                "a8-1.grenoble.iot-lab.info",
                "m3-2.grenoble.iot-lab.info",
                "m3-10.grenoble.iot-lab.info",
            ],
            "1": ["m3-3.grenoble.iot-lab.info"],
        }

    def test_nodes_sorted_by_site_first(self):
        ret = {"0": {"m3-1.saclay.iot-lab.info": "", "m3-5.lille.iot-lab.info": ""}}
        assert nodes_by_result(ret) == {
            "0": ["m3-5.lille.iot-lab.info", "m3-1.saclay.iot-lab.info"]
        }

    def test_int_codes_become_strings(self):
        assert nodes_by_result({0: {"m3-1.grenoble.iot-lab.info": ""}}) == {
            "0": ["m3-1.grenoble.iot-lab.info"]
        }

    def test_empty(self):
        assert nodes_by_result({}) == {}
