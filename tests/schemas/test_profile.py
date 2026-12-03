# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for profile schemas: M3Consumption, M3Radio, M3Profile, discriminator."""

import pytest

from app.schemas.profile import A8Profile, M3Profile


class TestProfiles:
    def test_m3_profile_discriminator(self):
        from pydantic import TypeAdapter

        from app.schemas.profile import Profile

        p = TypeAdapter(Profile).validate_python(
            {"profilename": "test", "nodearch": "m3"}
        )
        assert isinstance(p, M3Profile)

    def test_a8_profile_discriminator(self):
        from pydantic import TypeAdapter

        from app.schemas.profile import Profile

        p = TypeAdapter(Profile).validate_python(
            {"profilename": "test", "nodearch": "a8"}
        )
        assert isinstance(p, A8Profile)

    def test_profile_validate_valid(self):
        from app.schemas.profile import M3Consumption

        p = M3Profile(
            profilename="myprofile",
            nodearch="m3",
            consumption=M3Consumption(
                current=True, voltage=True, power=True, period=8244, average=1
            ),
        )
        p.validate_fields()

    def test_profile_invalid_name_spaces(self):
        with pytest.raises(ValueError, match="Invalid profile name"):
            M3Profile(profilename="bad name", nodearch="m3").validate_fields()

    def test_profile_empty_name(self):
        with pytest.raises(ValueError, match="Invalid profile name"):
            M3Profile(profilename="", nodearch="m3").validate_fields()

    def test_profile_serialization_round_trip(self):
        p = M3Profile(profilename="myprofile", nodearch="m3")
        data = p.model_dump(exclude_none=True)
        assert data["profilename"] == "myprofile"
        assert data["nodearch"] == "m3"


class TestM3Consumption:
    def _valid(self):
        from app.schemas.profile import M3Consumption

        return M3Consumption(
            current=True, voltage=True, power=True, period=8244, average=1
        )

    def test_valid_passes(self):
        self._valid().validate_fields()

    def test_missing_field_raises(self):
        from app.schemas.profile import M3Consumption

        with pytest.raises(ValueError, match="all parameters"):
            M3Consumption(
                current=True, voltage=True, power=True, period=8244
            ).validate_fields()

    def test_invalid_period_raises(self):
        from app.schemas.profile import M3Consumption

        with pytest.raises(ValueError, match="valid consumption period"):
            M3Consumption(
                current=True, voltage=True, power=True, period=999, average=1
            ).validate_fields()

    def test_invalid_average_raises(self):
        from app.schemas.profile import M3Consumption

        with pytest.raises(ValueError, match="valid consumption average"):
            M3Consumption(
                current=True, voltage=True, power=True, period=8244, average=3
            ).validate_fields()

    def test_conversion_time_too_small_raises(self):
        from app.schemas.profile import M3Consumption

        # period=140, average=1 → 140*1*2=280 < 664
        with pytest.raises(ValueError, match="conversion times"):
            M3Consumption(
                current=True, voltage=True, power=True, period=140, average=1
            ).validate_fields()


class TestM3Radio:
    def test_valid_rssi(self):
        from app.schemas.profile import M3Radio

        M3Radio(
            mode="rssi", channels=[11, 12], period=100, num_per_channel=10
        ).validate_fields()

    def test_valid_sniffer(self):
        from app.schemas.profile import M3Radio

        M3Radio(mode="sniffer", channels=[11]).validate_fields()

    def test_missing_channels_raises(self):
        from app.schemas.profile import M3Radio

        with pytest.raises(ValueError, match="all parameters"):
            M3Radio(mode="rssi").validate_fields()

    def test_channel_out_of_range_raises(self):
        from app.schemas.profile import M3Radio

        with pytest.raises(ValueError, match="valid radio channels"):
            M3Radio(
                mode="rssi", channels=[10], period=100, num_per_channel=1
            ).validate_fields()

    def test_rssi_missing_period_raises(self):
        from app.schemas.profile import M3Radio

        with pytest.raises(ValueError, match="valid period"):
            M3Radio(mode="rssi", channels=[11], num_per_channel=1).validate_fields()

    def test_rssi_invalid_num_per_channel_raises(self):
        from app.schemas.profile import M3Radio

        # single channel must have num_per_channel == 0
        with pytest.raises(ValueError, match="number of measure"):
            M3Radio(
                mode="rssi", channels=[11], period=100, num_per_channel=5
            ).validate_fields()

    def test_sniffer_multiple_channels_raises(self):
        from app.schemas.profile import M3Radio

        with pytest.raises(ValueError, match="sniffer with good parameters"):
            M3Radio(mode="sniffer", channels=[11, 12]).validate_fields()

    def test_sniffer_with_period_raises(self):
        from app.schemas.profile import M3Radio

        with pytest.raises(ValueError, match="sniffer with good parameters"):
            M3Radio(mode="sniffer", channels=[11], period=100).validate_fields()

    def test_invalid_mode_raises(self):
        from app.schemas.profile import M3Radio

        with pytest.raises(ValueError, match="valid radio mode"):
            M3Radio(mode="jammer", channels=[11]).validate_fields()


class TestM3ProfileValidation:
    def test_invalid_power_raises(self):
        with pytest.raises(ValueError, match="power mode"):
            M3Profile(
                profilename="p1", nodearch="m3", power="battery"
            ).validate_fields()

    def test_no_radio_no_consumption_raises(self):
        with pytest.raises(ValueError, match="radio, consumption or events"):
            M3Profile(profilename="p1", nodearch="m3").validate_fields()

    def test_valid_with_outputs_streaming_events(self):
        p = M3Profile.model_validate(
            {
                "profilename": "p1",
                "nodearch": "m3",
                "outputs": ["oml", "jsonl", "streaming"],
                "streaming": {"period": 100, "streams": ["consumption", "event"]},
                "events": {"gpios": ["gpio1", "gpio2"]},
            }
        )
        # events only: valid monitoring configuration
        p.validate_fields()
        assert p.model_dump(exclude_none=True)["streaming"] == {
            "period": 100,
            "streams": ["consumption", "event"],
        }

    @pytest.mark.parametrize(
        "extra",
        [
            {"outputs": ["csv"]},
            {"streaming": {"period": -1}},
            {"streaming": {"streams": ["sniffer"]}},
            {"streaming": {"streams": []}},
            {"events": {"gpios": []}},
            {"events": {"gpios": ["bad name!"]}},
        ],
    )
    def test_invalid_outputs_streaming_events(self, extra):
        p = M3Profile.model_validate(
            {"profilename": "p1", "nodearch": "m3", "events": {"gpios": ["gpio1"]}}
            | extra
        )
        with pytest.raises(ValueError):
            p.validate_fields()

    def test_valid_with_radio(self):
        from app.schemas.profile import M3Radio

        M3Profile(
            profilename="p1",
            nodearch="m3",
            radio=M3Radio(mode="sniffer", channels=[11]),
        ).validate_fields()


class TestProfileDiscriminator:
    def test_wsn430_nodearch_rejected(self):
        from pydantic import TypeAdapter, ValidationError

        from app.schemas.profile import Profile

        with pytest.raises((ValueError, ValidationError)):
            TypeAdapter(Profile).validate_python(
                {"profilename": "test", "nodearch": "wsn430"}
            )

    def test_custom_profile_accepted(self):
        from pydantic import TypeAdapter

        from app.schemas.profile import CustomProfile, Profile

        p = TypeAdapter(Profile).validate_python(
            {"profilename": "test", "nodearch": "custom"}
        )
        assert isinstance(p, CustomProfile)
