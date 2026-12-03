# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for common enums: Archi and ArchiRadio."""

import pytest

from app.schemas.common import Archi, ArchiRadio


class TestArchiEnums:
    def test_archi_radio_m3(self):
        assert ArchiRadio("m3:at86rf231") == ArchiRadio.m3_at86rf231

    def test_archi_radio_samr21(self):
        assert ArchiRadio("samr21:at86rf233") == ArchiRadio.samr21_at86rf233

    def test_archi_radio_nrf52dk(self):
        assert ArchiRadio("nrf52dk:ble") == ArchiRadio.nrf52dk_ble

    def test_archi_radio_rejects_wsn430(self):
        with pytest.raises(ValueError):
            ArchiRadio("wsn430:cc1101")

    def test_archi_radio_rejects_unknown(self):
        with pytest.raises(ValueError):
            ArchiRadio("unknown:radio")

    def test_archi_m3(self):
        assert Archi("m3") == Archi.m3

    def test_archi_samr21(self):
        assert Archi("samr21") == Archi.samr21

    def test_archi_rejects_wsn430(self):
        with pytest.raises(ValueError):
            Archi("wsn430")

    def test_all_archi_radio_values(self):
        assert len(ArchiRadio) == 16

    def test_all_archi_values(self):
        assert len(Archi) == 16
