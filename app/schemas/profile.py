# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.common import NAME_PATTERN
from app.schemas.streaming import IOTLAB_DESTINATION, check_destination_name

_CONSUMPTION_PERIODS = {140, 204, 332, 588, 1100, 2116, 4156, 8244}
_CONSUMPTION_AVERAGES = {1, 4, 16, 64, 128, 256, 512, 1024}
_MIN_INA226_PM = 332 * 1 * 2


class M3Consumption(BaseModel):
    current: bool | None = None
    voltage: bool | None = None
    power: bool | None = None
    period: int | None = None
    average: int | None = None

    def validate_fields(self) -> None:
        if any(
            v is None
            for v in (self.current, self.voltage, self.power, self.period, self.average)
        ):
            raise ValueError(
                "You must set a consumption measurement configuration "
                "with all parameters"
            )
        if self.period not in _CONSUMPTION_PERIODS:
            raise ValueError(
                "You must set a valid consumption period in microseconds: "
                f"{_CONSUMPTION_PERIODS}"
            )
        if self.average not in _CONSUMPTION_AVERAGES:
            raise ValueError(
                "You must set a valid consumption average value: "
                f"{_CONSUMPTION_AVERAGES}"
            )
        if (
            self.current or self.voltage or self.power
        ) and self.period * self.average * 2 < _MIN_INA226_PM:
            raise ValueError(
                "You must set a valid consumption conversion times "
                f"(period*average*2) >= {_MIN_INA226_PM}"
            )


class M3Radio(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    mode: str | None = None
    channels: list[int] | None = None
    period: int | None = None
    num_per_channel: int | None = Field(None, alias="num_per_channel")

    def validate_fields(self) -> None:
        if not (self.mode and self.channels):
            raise ValueError("You must set a radio configuration with all parameters")
        for ch in self.channels:
            if not (11 <= ch <= 26):
                raise ValueError(
                    "You must set a valid radio channels list "
                    "with values in range 11..26"
                )
        if self.mode == "rssi":
            if self.period is None or not (1 <= self.period <= 65535):
                raise ValueError("You must set a valid period value in range 1..65535")
            if (
                self.num_per_channel is None
                or (len(self.channels) == 1 and self.num_per_channel != 0)
                or (len(self.channels) > 1 and not (1 <= self.num_per_channel <= 255))
            ):
                raise ValueError(
                    "You must set a valid number of measure by channels value "
                    "in range 0..255"
                )
        elif self.mode == "sniffer":
            if (
                len(self.channels) != 1
                or self.period is not None
                or self.num_per_channel is not None
            ):
                raise ValueError(
                    "You must set a Radio mode sniffer with good parameters"
                )
        else:
            raise ValueError("You must set a valid radio mode: sniffer or rssi")


_OUTPUTS = ("oml", "jsonl", "streaming")
_STREAMS = ("consumption", "radio", "event")
_STREAMING_MAX_PERIOD = 3600 * 1000
# the hosted database keeps millisecond timestamps
_IOTLAB_MIN_PERIOD = 1
_MAX_EXTERNAL_DESTINATIONS = 2


class ProfileStreaming(BaseModel):
    """Streaming of the measures: downsampling period (ms), streams, names
    of the destinations of the user (default: iotlab, the hosted database)"""

    period: int | None = None
    streams: list[str] | None = None
    destinations: list[str] | None = None

    def get_destinations(self) -> list[str]:
        if self.destinations is None:
            return [IOTLAB_DESTINATION]
        return self.destinations

    def get_external_destinations(self) -> list[str]:
        return [d for d in self.get_destinations() if d != IOTLAB_DESTINATION]

    def validate_fields(self) -> None:
        if self.period is not None and not (0 <= self.period <= _STREAMING_MAX_PERIOD):
            raise ValueError(
                "You must set a valid streaming period in milliseconds: "
                f"0..{_STREAMING_MAX_PERIOD}"
            )
        if self.streams is not None:
            if not self.streams or any(s not in _STREAMS for s in self.streams):
                raise ValueError(f"You must set valid streams: {_STREAMS}")
        destinations = self.get_destinations()
        if not destinations:
            raise ValueError("You must set at least one streaming destination")
        for name in destinations:
            check_destination_name(name)
        if len(set(destinations)) != len(destinations):
            raise ValueError("A streaming destination is set several times")
        if len(self.get_external_destinations()) > _MAX_EXTERNAL_DESTINATIONS:
            raise ValueError(
                f"You must set at most {_MAX_EXTERNAL_DESTINATIONS} streaming "
                f"destinations besides {IOTLAB_DESTINATION}"
            )
        if (
            IOTLAB_DESTINATION in destinations
            and self.period is not None
            and self.period < _IOTLAB_MIN_PERIOD
        ):
            raise ValueError(
                f"You must set a streaming period of at least {_IOTLAB_MIN_PERIOD} "
                f"ms with the destination {IOTLAB_DESTINATION}"
            )


class ProfileEvents(BaseModel):
    """Events of GPIO lines, names of the node lines"""

    gpios: list[str] | None = None

    def validate_fields(self) -> None:
        if not self.gpios or any(
            not re.match(NAME_PATTERN, gpio) for gpio in self.gpios
        ):
            raise ValueError("You must set the names of the GPIO lines of the events")


class M3Profile(BaseModel):
    nodearch: Literal["m3"] = "m3"
    profilename: str | None = Field(None, alias="profilename")
    power: str = "dc"
    consumption: M3Consumption | None = None
    radio: M3Radio | None = None
    # measures outputs: oml (default), jsonl, streaming
    outputs: list[str] | None = None
    streaming: ProfileStreaming | None = None
    events: ProfileEvents | None = None

    def is_streaming(self) -> bool:
        return self.outputs is not None and "streaming" in self.outputs

    def get_external_destinations(self) -> list[str]:
        """Destinations of the user the measures are streamed to"""
        if not self.is_streaming():
            return []
        return (self.streaming or ProfileStreaming()).get_external_destinations()

    def validate_fields(self) -> None:
        if not self.profilename or not re.match(NAME_PATTERN, self.profilename):
            raise ValueError("Invalid profile name")
        if self.power != "dc":
            raise ValueError(
                "You must define a right power mode (eg. battery is disable)"
            )
        if self.radio is None and self.consumption is None and self.events is None:
            raise ValueError(
                "You must set a radio, consumption or events monitoring configuration"
            )
        if self.consumption:
            self.consumption.validate_fields()
        if self.radio:
            self.radio.validate_fields()
        if self.outputs is not None and any(o not in _OUTPUTS for o in self.outputs):
            raise ValueError(f"You must set valid measures outputs: {_OUTPUTS}")
        if self.streaming:
            self.streaming.validate_fields()
        if self.events:
            self.events.validate_fields()


class A8Profile(M3Profile):
    nodearch: Literal["a8"] = "a8"  # type: ignore[assignment]


class CustomProfile(M3Profile):
    nodearch: Literal["custom"] = "custom"  # type: ignore[assignment]


Profile = Annotated[
    M3Profile | A8Profile | CustomProfile,
    Field(discriminator="nodearch"),
]
