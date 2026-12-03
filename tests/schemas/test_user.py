# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for user, group, and email request schemas."""

import pytest

from app.schemas.user import Group, SendEmailRequest, User


class TestUser:
    def test_valid_login(self):
        User(login="alice").validate_fields()

    def test_invalid_login_uppercase(self):
        with pytest.raises(ValueError, match="Invalid login"):
            User(login="Alice").validate_fields()

    def test_invalid_login_too_short(self):
        with pytest.raises(ValueError, match="Invalid login"):
            User(login="ab").validate_fields()

    def test_invalid_login_starts_with_digit(self):
        with pytest.raises(ValueError, match="Invalid login"):
            User(login="1alice").validate_fields()

    def test_valid_login_boundary(self):
        User(login="abcd").validate_fields()

    def test_valid_email(self):
        User(email="alice@example.com").validate_fields()

    def test_invalid_email(self):
        with pytest.raises(ValueError, match="Invalid email"):
            User(email="not-an-email").validate_fields()

    def test_valid_password(self):
        u = User(login="alice")
        u.password = "Secret1!"
        u.validate_fields()

    def test_invalid_password_no_upper(self):
        u = User(login="alice")
        u.password = "secret1!"
        with pytest.raises(ValueError, match="Invalid password"):
            u.validate_fields()

    def test_invalid_password_too_short(self):
        u = User(login="alice")
        u.password = "Se1!"
        with pytest.raises(ValueError, match="Invalid password"):
            u.validate_fields()

    def test_password_excluded_from_serialization(self):
        u = User(login="alice")
        u.password = "Secret1!"
        assert "password" not in u.model_dump()

    def test_sha256hash_excluded_from_serialization(self):
        u = User(login="alice", sha256hash="a" * 64)
        assert "sha256hash" not in u.model_dump()

    def test_is_active_true(self):
        assert User(status="active").is_active is True

    def test_is_active_false(self):
        assert User(status="inactive").is_active is False

    def test_valid_categories(self):
        for cat in ("Student", "Academic", "Startup", "Business"):
            User(category=cat).validate_fields()

    def test_invalid_category(self):
        with pytest.raises(ValueError, match="Invalid category"):
            User(category="Hobbyist").validate_fields()

    def test_no_fields_is_valid(self):
        User().validate_fields()


class TestGroup:
    def test_valid_group(self):
        Group(name="my-group", users=["alice", "bob1"]).validate_fields()

    def test_invalid_group_name_too_short(self):
        with pytest.raises(ValueError, match="Invalid group name"):
            Group(name="ab").validate_fields()

    def test_invalid_user_login_in_group(self):
        with pytest.raises(ValueError, match="Invalid user name"):
            Group(name="mygroup", users=["Alice"]).validate_fields()

    def test_group_default_empty_users(self):
        assert Group(name="mygroup").users == []


class TestSendEmailRequest:
    def test_defaults(self):
        r = SendEmailRequest()
        assert r.recipients == []
        assert r.subject == ""
        assert r.body == ""

    def test_full(self):
        r = SendEmailRequest(
            recipients=["alice@example.com"], subject="Hello", body="Hi there"
        )
        assert r.recipients == ["alice@example.com"]
        assert r.subject == "Hello"
        assert r.body == "Hi there"
