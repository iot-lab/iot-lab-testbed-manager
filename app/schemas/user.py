# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

import re
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

LOGIN_PATTERN = r"^[a-z][0-9a-z]{3,19}$"
HASH_PATTERN = r"^[A-Fa-f0-9]{64}$"
PASSWORD_PATTERN = (
    r"^(?=.*[A-Z])(?=.*[!@#$%^&*_=+\-/])(?=.*[0-9])(?=.*[a-z].*[a-z].*[a-z]).{8,}"
)
CATEGORY_PATTERN = r"^.*?(Student|Academic|Startup|Business).*$"
GROUP_NAME_PATTERN = r"^[A-Za-z0-9_-]{3,}$"


class UserState(StrEnum):
    active = "active"
    inactive = "inactive"


class User(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    firstName: str | None = Field(None, alias="firstName")
    lastName: str | None = Field(None, alias="lastName")
    email: str | None = None
    organization: str | None = None
    city: str | None = None
    country: str | None = None
    login: str | None = None
    # write-only: never returned in responses
    password: str | None = Field(None, exclude=True)
    sshkeys: list[str] | None = Field(None, alias="sshkeys")
    motivations: str | None = None
    status: str | None = None
    created: str | None = None
    category: str | None = None
    groups: set[str] | None = None
    sha256hash: str | None = Field(None, exclude=True)
    # Rights of the authenticated request, never returned in responses:
    # None for every right of the user (portal session, password), the
    # scopes of a personal token else
    scopes: frozenset[str] | None = Field(None, exclude=True)

    @property
    def is_active(self) -> bool:
        return self.status == UserState.active.value

    def validate_fields(self) -> None:
        if self.login and not re.match(LOGIN_PATTERN, self.login):
            raise ValueError(f"Invalid login value: {self.login}")
        _email_re = (
            r"^[_A-Za-z0-9\-\+]+(\.[_A-Za-z0-9\-]+)*"
            r"@[A-Za-z0-9\-]+(\.[A-Za-z0-9]+)*(\.[A-Za-z]{2,})$"
        )
        if self.email and not re.match(_email_re, self.email):
            raise ValueError(f"Invalid email value: {self.email}")
        if self.category and not re.match(CATEGORY_PATTERN, self.category):
            raise ValueError(f"Invalid category value: {self.category}")
        if self.password and not re.match(PASSWORD_PATTERN, self.password):
            raise ValueError(
                "Invalid password: needs upper/lower case letters,"
                " digit, special character, min length 8"
            )


class Group(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    name: str
    users: list[str] = Field(default_factory=list)

    def validate_fields(self) -> None:
        if not re.match(GROUP_NAME_PATTERN, self.name):
            raise ValueError(f"Invalid group name: {self.name}")
        for login in self.users:
            if not re.match(LOGIN_PATTERN, login):
                raise ValueError(f"Invalid user name: {login}")


class NewPassword(BaseModel):
    old_password: str
    new_password: str
    confirm_new_password: str


class PasswordResetConfirm(BaseModel):
    """New password of an account, with the code of its reset link"""

    login: str = Field(max_length=64)
    expires: int = Field(strict=True, ge=0)
    code: str = Field(max_length=128)
    password: str = Field(max_length=256)


class SendEmailRequest(BaseModel):
    recipients: list[str] = Field(default_factory=list)
    subject: str = ""
    body: str = ""


class StreamingUser(BaseModel):
    """User and tenant of its streamed measures"""

    login: str
    account_id: int
