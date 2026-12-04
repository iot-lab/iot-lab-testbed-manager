# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Destinations of the streamed measures of a user

The hosted database is the destination `iotlab`, always available. The
others are endpoints of the user receiving InfluxDB line protocol over
HTTPS; the streaming proxy forwards the measures of the experiments there.
"""

import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel

from app.schemas.common import NAME_PATTERN

IOTLAB_DESTINATION = "iotlab"
DESTINATION_NAME_MAX_LENGTH = 32
DESTINATION_URL_MAX_LENGTH = 2048

DestinationAuth = Literal["none", "token", "bearer", "basic"]


def check_destination_name(name: str) -> None:
    """:raises ValueError: not a valid destination name"""
    if (
        not name
        or len(name) > DESTINATION_NAME_MAX_LENGTH
        or not re.match(NAME_PATTERN, name)
    ):
        raise ValueError(
            "You must set a valid destination name: letters, digits, '_' and "
            f"'-', at most {DESTINATION_NAME_MAX_LENGTH} characters"
        )


class StreamingDestination(BaseModel):
    """A destination as set by the user: the secret is write only

    secret: the token (auth token or bearer), or "<user>:<password>" (auth
    basic). None when modifying: the stored secret is kept.
    """

    name: str
    url: str
    auth: DestinationAuth = "none"
    secret: str | None = None

    def validate_fields(self) -> None:
        check_destination_name(self.name)
        if self.name == IOTLAB_DESTINATION:
            raise ValueError(f"The destination name {IOTLAB_DESTINATION} is reserved")
        if len(self.url) > DESTINATION_URL_MAX_LENGTH:
            raise ValueError("The destination URL is too long")
        url = urlsplit(self.url)
        if url.scheme != "https" or not url.hostname:
            raise ValueError("You must set an https:// destination URL")
        if url.username is not None or url.fragment:
            raise ValueError(
                "The destination URL can't hold credentials or a fragment: "
                "set them in the authentication"
            )
        if self.secret is not None and self.auth == "none":
            raise ValueError("A destination without authentication has no secret")
        if self.secret is not None and self.auth == "basic" and ":" not in self.secret:
            raise ValueError("The basic authentication secret is <user>:<password>")


class StreamingDestinationInfo(BaseModel):
    """A destination as shown to the user: whether a secret is set"""

    name: str
    url: str
    auth: DestinationAuth
    secret_set: bool


class StreamingDestinationAccess(BaseModel):
    """A destination with its secret, for the streaming proxy only"""

    name: str
    url: str
    auth: DestinationAuth
    secret: str | None = None
