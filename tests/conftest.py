import os
from pathlib import Path

# Load test environment variables before importing app
_env_file = Path(__file__).parent / ".env.test"
if _env_file.exists():
    for line in _env_file.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip())


# @pytest.fixture
# def client() -> TestClient:
#     return TestClient(app)
