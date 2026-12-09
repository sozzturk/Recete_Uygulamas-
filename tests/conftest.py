import os

# Never touch the real ./data/audit.db during tests: default to an in-memory database.
os.environ.setdefault("DATABASE_URL", "sqlite://")

import pytest  # noqa: E402

from app.api import dependencies  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_audit_repository(monkeypatch):
    """Each test starts without a cached repository; tests opt in by patching _get_repository."""
    dependencies._repository_cache.clear()
    monkeypatch.setattr(dependencies, "_get_repository", lambda: None)
    yield
    dependencies._repository_cache.clear()
