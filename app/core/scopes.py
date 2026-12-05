# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Scopes of the tokens

A route lists the scopes it accepts (require_scopes in app.core.security).
The portal session and a Basic password carry every right of the user; a
personal token carries only its scopes, never account nor tokens: a stolen
token can neither lock the user out nor create its successor.
"""

# Scopes a personal token may carry (admin for admins only)
PERSONAL_SCOPES: frozenset[str] = frozenset(
    {
        "read",
        "experiments",
        "profiles",
        "firmwares",
        "streaming",
        "destinations",
        "ssh-keys:add",
        "admin",
    }
)

# Scopes of a personal token when none are asked
DEFAULT_SCOPES: frozenset[str] = frozenset(
    {"read", "experiments", "profiles", "firmwares", "streaming"}
)

# Never in a personal token, even if its claims say so
FORBIDDEN_IN_TOKENS: frozenset[str] = frozenset({"account", "tokens"})
