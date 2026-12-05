# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Personal tokens and portal session: requests and answers"""

import re
from datetime import UTC, date, datetime, timedelta

from pydantic import BaseModel, Field

DEFAULT_EXPIRES = "1y"
_DURATIONS: dict[str, timedelta] = {
    "7d": timedelta(days=7),
    "30d": timedelta(days=30),
    "90d": timedelta(days=90),
    "1y": timedelta(days=365),
}
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def parse_expires(value: str, now: datetime) -> datetime | None:
    """Expiry of a token: 7d, 30d, 90d, 1y, never (None) or an ISO date
    (the end of that day, UTC). ValueError for another value or a past
    date.

    >>> now = datetime(2026, 12, 5, 12, tzinfo=UTC)
    >>> parse_expires("7d", now).isoformat()
    '2026-12-12T12:00:00+00:00'
    >>> parse_expires("2027-01-31", now).isoformat()
    '2027-01-31T23:59:59+00:00'
    >>> parse_expires("never", now) is None
    True
    """
    if value == "never":
        return None
    if value in _DURATIONS:
        return now + _DURATIONS[value]
    if not _DATE.fullmatch(value):
        raise ValueError(
            f"Invalid expires {value!r}: 7d, 30d, 90d, 1y, never or YYYY-MM-DD"
        )
    day = date.fromisoformat(value)
    end = datetime(day.year, day.month, day.day, 23, 59, 59, tzinfo=UTC)
    if end <= now:
        raise ValueError(f"Invalid expires {value!r}: the date is past")
    return end


class TokenCreate(BaseModel):
    """A personal token asked by an authenticated user (/user/tokens)"""

    name: str = Field(min_length=1, max_length=100)
    # None: DEFAULT_SCOPES
    scopes: list[str] | None = None
    expires: str = DEFAULT_EXPIRES


class TokenRequest(TokenCreate):
    """A personal token asked with the password (/auth/token); without the
    login and the password in the body, those of the Basic header"""

    login: str | None = None
    password: str | None = None


class SessionRequest(BaseModel):
    login: str
    password: str


class TokenCreated(BaseModel):
    """The only answer that contains the token"""

    token: str
    jti: str
    name: str
    scopes: list[str]
    expires: str | None


class TokenInfo(BaseModel):
    """A valid token of the user, without its value"""

    jti: str
    name: str
    scopes: list[str]
    kind: str
    created: str
    expires: str | None
    last_used: str | None
