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
    from app.core.node_cache import get_node_cache

    get_node_cache().invalidate()
    yield
    get_node_cache().invalidate()
