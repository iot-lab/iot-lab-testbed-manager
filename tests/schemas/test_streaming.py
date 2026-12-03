# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for the streaming destinations schemas."""

import pytest

from app.schemas.profile import ProfileStreaming
from app.schemas.streaming import StreamingDestination


@pytest.mark.parametrize(
    "fields",
    [
        {"auth": "token", "secret": "t"},
        {"auth": "bearer", "secret": "t"},
        {"auth": "basic", "secret": "user:password"},
        {"auth": "none"},
        {"url": "https://vm.example.org:8428/influx/write"},
    ],
)
def test_destination_valid(fields):
    StreamingDestination.model_validate(
        {"name": "my-lab_1", "url": "https://influx.example.org/api/v2/write"} | fields
    ).validate_fields()


@pytest.mark.parametrize(
    ("fields", "error"),
    [
        ({"name": ""}, "valid destination name"),
        ({"name": "bad name"}, "valid destination name"),
        ({"name": "x" * 33}, "valid destination name"),
        ({"name": "iotlab"}, "reserved"),
        ({"url": "http://influx.example.org/write"}, "https://"),
        ({"url": "https:///write"}, "https://"),
        ({"url": "https://user:pw@influx.example.org/write"}, "credentials"),
        ({"url": "https://influx.example.org/write#x"}, "credentials"),
        ({"url": "https://influx.example.org/" + "x" * 2048}, "too long"),
        ({"auth": "none", "secret": "t"}, "no secret"),
        ({"auth": "basic", "secret": "nocolon"}, "<user>:<password>"),
    ],
)
def test_destination_invalid(fields, error):
    destination = StreamingDestination.model_validate(
        {"name": "mylab", "url": "https://influx.example.org/write", "auth": "token"}
        | fields
    )
    with pytest.raises(ValueError, match=error):
        destination.validate_fields()


def test_profile_streaming_destinations():
    assert ProfileStreaming().get_destinations() == ["iotlab"]
    streaming = ProfileStreaming(period=0, destinations=["lab1", "lab2"])
    streaming.validate_fields()
    assert streaming.get_external_destinations() == ["lab1", "lab2"]
    ProfileStreaming(
        period=1, destinations=["iotlab", "lab1", "lab2"]
    ).validate_fields()


@pytest.mark.parametrize(
    ("fields", "error"),
    [
        ({"destinations": []}, "at least one"),
        ({"destinations": ["bad name"]}, "valid destination name"),
        ({"destinations": ["lab1", "lab1"]}, "several times"),
        ({"destinations": ["lab1", "lab2", "lab3"]}, "at most 2"),
        # the hosted database keeps millisecond timestamps
        ({"period": 0}, "at least 1 ms"),
        ({"period": 0, "destinations": ["iotlab", "lab1"]}, "at least 1 ms"),
    ],
)
def test_profile_streaming_destinations_invalid(fields, error):
    with pytest.raises(ValueError, match=error):
        ProfileStreaming.model_validate(fields).validate_fields()
