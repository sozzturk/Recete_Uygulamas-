import os

# Never touch the real ./data/audit.db during tests: default to an in-memory database.
os.environ.setdefault("DATABASE_URL", "sqlite://")

import pytest  # noqa: E402

from app.api import dependencies  # noqa: E402


def _reset_caches():
    for engine in dependencies._engine_cache.values():
        engine.dispose()
    dependencies._engine_cache.clear()
    dependencies._repository_cache.clear()
    dependencies._rule_repository_cache.clear()


@pytest.fixture(autouse=True)
def _isolated_audit_repository(monkeypatch):
    """Each test starts without a cached repository; tests opt in by patching _get_repository."""
    _reset_caches()
    monkeypatch.setattr(dependencies, "_get_repository", lambda: None)
    monkeypatch.setattr(dependencies, "_get_rule_repository", lambda: None)  # rules then come from the JSON file
    yield
    _reset_caches()
