# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for generate_password utility."""

import string

from app.utils.passwords import generate_password

SPECIAL = set("!@#$%^&*_=+-/")


class TestGeneratePassword:
    def test_default_length_in_range(self):
        pw = generate_password()
        assert 8 <= len(pw) <= 12

    def test_custom_length_in_range(self):
        pw = generate_password(min_len=14, max_len=20)
        assert 14 <= len(pw) <= 20

    def test_contains_uppercase(self):
        pw = generate_password()
        assert any(c in string.ascii_uppercase for c in pw)

    def test_contains_lowercase(self):
        pw = generate_password()
        assert any(c in string.ascii_lowercase for c in pw)

    def test_contains_digit(self):
        pw = generate_password()
        assert any(c in string.digits for c in pw)

    def test_contains_special(self):
        pw = generate_password()
        assert any(c in SPECIAL for c in pw)

    def test_only_allowed_chars(self):
        allowed = set(string.ascii_letters + string.digits) | SPECIAL
        for _ in range(20):
            pw = generate_password()
            assert set(pw) <= allowed

    def test_returns_string(self):
        assert isinstance(generate_password(), str)

    def test_randomness(self):
        passwords = {generate_password() for _ in range(20)}
        assert len(passwords) > 1

    def test_exact_length_when_min_equals_max(self):
        pw = generate_password(min_len=10, max_len=10)
        assert len(pw) == 10
