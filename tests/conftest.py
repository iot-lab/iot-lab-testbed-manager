# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

import os
from pathlib import Path

import pytest

# Load test environment variables before importing app
_env_file = Path(__file__).parent / ".env.test"
if _env_file.exists():
    for line in _env_file.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip())


@pytest.fixture(autouse=True)
def _reset_node_cache():
    """Clear the process-wide node-properties cache between tests.

    The cache is shared across OarClient instances for the lifetime of the
    process, so it must be reset so one test's data never leaks into another.
    """
    from app.clients.oar_client import reset_states_cache
    from app.core.node_cache import get_node_cache

    get_node_cache().invalidate()
    reset_states_cache()
    yield
    get_node_cache().invalidate()
    reset_states_cache()


@pytest.fixture(autouse=True)
def _reset_auth_cache():
    """Clear the process-wide authentication cache between tests, so that a
    user authenticated by one test is not by the next."""
    from app.core.auth_cache import get_auth_cache

    get_auth_cache().clear()
    yield
    get_auth_cache().clear()


@pytest.fixture(autouse=True)
def _reset_ldap_pools():
    """Close the LDAP connections kept by the process between tests: a
    connection mocked in one test must never serve another."""
    from app.clients.ldap_client import clear_pools

    clear_pools()
    yield
    clear_pools()
