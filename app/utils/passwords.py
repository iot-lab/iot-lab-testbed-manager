# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

import random
import string


def generate_password(min_len: int = 8, max_len: int = 12) -> str:
    """Generate a password satisfying the complexity requirements."""
    special = "!@#$%^&*_=+-/"
    length = random.randint(min_len, max_len)
    chars = (
        [random.choice(string.ascii_uppercase)]
        + [random.choice(special)]
        + [random.choice(string.digits)]
        + [random.choice(string.ascii_lowercase) for _ in range(3)]
        + [
            random.choice(string.ascii_letters + string.digits + special)
            for _ in range(length - 6)
        ]
    )
    random.shuffle(chars)
    return "".join(chars)
