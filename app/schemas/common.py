# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

from enum import StrEnum
from typing import Annotated

from pydantic import BeforeValidator


def _int_to_str(value: object) -> object:
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return value


# A node reference in an experiment: a network address for physical nodes,
# or an alias for alias experiments. The webportal and the CLI send aliases as
# JSON integers (Jackson coerced them to strings for the Java service).
NodeRef = Annotated[str, BeforeValidator(_int_to_str)]

NAME_PATTERN = r"^[0-9A-Za-z_-]*$"
FILE_NAME_PATTERN = r"^[0-9A-Za-z_-]+(\.[0-9A-Za-z_-]+)?$"
# archi[:radio] of an alias experiment, e.g. "m3:at86rf231",
# "jetson-orin:ampere", or "openmoteb" (archis without radio part in OAR:
# openmoteb, esp32-c6c1, walt). Any value the testbed reports is accepted (an
# unknown one selects no OAR resource); the pattern only keeps it safe in the
# OAR resource request.
ARCHI_RADIO_PATTERN = r"^[0-9a-z_-]+(:[0-9a-z_-]+)?$"


class ResourceType(StrEnum):
    predefined = "predefined"
    userdefined = "userdefined"
    all = "all"


class ArchiRadio(StrEnum):
    """All supported node architecture:radio combinations."""

    a8_at86rf231 = "a8:at86rf231"
    arduino_zero_xbee = "arduino-zero:xbee"
    firefly_multi = "firefly:multi"
    frdm_kw41z_multi = "frdm-kw41z:multi"
    m3_at86rf231 = "m3:at86rf231"
    microbit_ble = "microbit:ble"
    nrf51dk_ble = "nrf51dk:ble"
    nrf52dk_ble = "nrf52dk:ble"
    nrf52840dk_multi = "nrf52840dk:multi"
    nrf52840mdk_multi = "nrf52840mdk:multi"
    phynode_kw2xrf = "phynode:kw2xrf"
    rtl_sdr_none = "rtl-sdr:none"
    st_lrwan1_sx1276 = "st-lrwan1:sx1276"
    st_iotnode_multi = "st-iotnode:multi"
    samr21_at86rf233 = "samr21:at86rf233"
    samr30_at86rf212b = "samr30:at86rf212b"


class Archi(StrEnum):
    """Base node architecture identifiers (without radio part)."""

    a8 = "a8"
    arduino_zero = "arduino-zero"
    firefly = "firefly"
    frdm_kw41z = "frdm-kw41z"
    m3 = "m3"
    microbit = "microbit"
    nrf51dk = "nrf51dk"
    nrf52dk = "nrf52dk"
    nrf52840dk = "nrf52840dk"
    nrf52840mdk = "nrf52840mdk"
    phynode = "phynode"
    rtl_sdr = "rtl-sdr"
    st_lrwan1 = "st-lrwan1"
    st_iotnode = "st-iotnode"
    samr21 = "samr21"
    samr30 = "samr30"
