# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Schemas of the radio measures."""

import pytest
from pydantic import ValidationError

from app.schemas.radio import MeasureDescription, measure_id, parse_date

DESCRIPTION = {
    "site": "lille",
    "radio": "ieee802154",
    "start": "2026-12-04T22:00:12Z",
    "stop": "2026-12-05T00:01:40Z",
    "channels": [11, 26],
    "powers": [-17, 3],
    "default": {"channel": 26, "power": 3},
    "frame_size": 50,
    "frames": 50,
    "candidates": 256,
    "measured": 250,
    "complete": True,
}


def test_id_of_a_measure_from_its_start() -> None:
    assert measure_id("2026-12-04T22:00:12Z") == "20261204T220012Z"
    assert parse_date("2026-12-04T22:00:12Z").isoformat() == "2026-12-04T22:00:12+00:00"
    with pytest.raises(ValueError):
        measure_id("2026-12-04 22:00")


def test_description_keeps_what_it_does_not_know() -> None:
    description = MeasureDescription.model_validate(
        {**DESCRIPTION, "tool": "2.0.0", "boards": {"m3:at86rf231": {}}}
    )

    assert description.experiment is None
    assert description.default.channel == 26
    assert description.model_dump()["tool"] == "2.0.0"


@pytest.mark.parametrize(
    "change",
    [
        {"site": "Lille/../"},
        {"radio": "lora"},
        {"stop": "soon"},
        {"powers": []},
        {"measured": -1},
        {"default": {"channel": 26}},
    ],
)
def test_invalid_description(change: dict) -> None:
    with pytest.raises(ValidationError):
        MeasureDescription.model_validate({**DESCRIPTION, **change})
