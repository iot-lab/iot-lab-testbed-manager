# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for site schemas: Site and Sites."""

from app.schemas.site import Site, Sites


class TestSite:
    def _props(self):
        return [
            {
                "network_address": "m3-1.grenoble.iot-lab.info",
                "archi": "m3:at86rf231",
                "mobile": "0",
            },
            {
                "network_address": "m3-2.grenoble.iot-lab.info",
                "archi": "m3:at86rf231",
                "mobile": "1",
            },
            {
                "network_address": "a8-1.grenoble.iot-lab.info",
                "archi": "a8:at86rf231",
                "mobile": "0",
            },
        ]

    def test_from_node_properties_archi_groups(self):
        site = Site.from_node_properties("grenoble", self._props())
        archi_names = {a.archi for a in (site.archis or [])}
        assert "m3:at86rf231" in archi_names
        assert "a8:at86rf231" in archi_names

    def test_from_node_properties_mobile_count(self):
        site = Site.from_node_properties("grenoble", self._props())
        m3 = next(a for a in (site.archis or []) if a.archi == "m3:at86rf231")
        assert m3.total == 2
        assert m3.mobile == 1

    def test_from_node_properties_empty(self):
        site = Site.from_node_properties("grenoble", [])
        assert site.archis == []


class TestSites:
    def test_from_site_names(self):
        sites = Sites.from_site_names(["grenoble", "paris"])
        assert {s.site for s in sites.items} == {"grenoble", "paris"}

    def test_from_node_properties(self):
        props = {
            "grenoble": [
                {
                    "network_address": "m3-1.grenoble.iot-lab.info",
                    "archi": "m3:at86rf231",
                    "mobile": "0",
                }
            ]
        }
        sites = Sites.from_node_properties(props)
        assert sites.items[0].site == "grenoble"
