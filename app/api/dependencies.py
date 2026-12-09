import logging
from functools import lru_cache

from sqlalchemy.engine import Engine

from app.application.use_cases import (
    AuditHistoryUseCase,
    AuditPrescriptionUseCase,
    BatchAuditUseCase,
    SeedDefaultRulesUseCase,
    UploadAuditUseCase,
)
from app.config import get_settings
from app.core.errors import AuditStorageError, StorageError
from app.core.ports import AuditRepositoryPort, RuleRepositoryPort
from app.infrastructure.audit_repository import SqlAlchemyAuditRepository
from app.infrastructure.database import create_db_engine
from app.infrastructure.rule_repository import SqlAlchemyRuleRepository
from app.infrastructure.sut_providers import (
    CachingSutRuleProvider,
    HttpSutRuleProvider,
    MockSutRuleProvider,
)
from app.infrastructure.rule_providers import JsonFileRuleProvider, MockRuleProvider


logger = logging.getLogger(__name__)
_engine_cache: dict[str, Engine] = {}
_repository_cache: dict[str, AuditRepositoryPort] = {}
_rule_repository_cache: dict[str, RuleRepositoryPort] = {}


def _get_engine(url: str) -> Engine:
    """One engine (connection pool) per DATABASE_URL, shared by all repositories."""
    engine = _engine_cache.get(url)
    if engine is None:
        engine = _engine_cache[url] = create_db_engine(url)  # invalid URL -> ValueError (fail fast)
    return engine


def _get_repository() -> AuditRepositoryPort | None:
    """Process-wide audit repository for DATABASE_URL (None when history is disabled).

    An invalid URL fails fast (ValueError); a database that is down is retried on the next
    request instead of caching the failure.
    """
    url = get_settings().database_url.strip()
    if not url:
        return None
    repository = _repository_cache.get(url)
    if repository is None:
        try:
            repository = SqlAlchemyAuditRepository(_get_engine(url))
        except AuditStorageError:
            return None  # already logged by the adapter; audits keep working without history
        _repository_cache[url] = repository
    return repository


def _get_rule_repository() -> RuleRepositoryPort | None:
    """Process-wide rule store for DATABASE_URL, seeded from RULES_FILE on first use.

    None only when no database is configured. A configured but unavailable database raises
    RuleStorageError (not cached, retried next request): audits must fail closed rather than run
    with a missing rule set.
    """
    settings = get_settings()
    url = settings.database_url.strip()
    if not url:
        return None
    repository = _rule_repository_cache.get(url)
    if repository is None:
        repository = SqlAlchemyRuleRepository(_get_engine(url))
        try:
            SeedDefaultRulesUseCase(JsonFileRuleProvider(settings.rules_file), repository).execute()
        except FileNotFoundError:
            logger.warning("Default rules file not found; the rule store was not seeded")
        if not repository.get_rules():
            logger.warning("The rule store has no enabled rules: audits will not check anything")
        _rule_repository_cache[url] = repository
    return repository


def initialize_storage() -> None:
    """Startup hook: create tables and seed default rules early (best effort).

    Database outages are logged and retried on demand; an invalid DATABASE_URL still fails fast.
    """
    try:
        if get_settings().rule_provider.lower() == "db":
            _get_rule_repository()
        _get_repository()
    except StorageError:
        logger.warning("Storage is not ready at startup; it will be retried on demand")


def _rule_provider():
    settings = get_settings()
    name = settings.rule_provider.lower()
    if name == "mock":
        return MockRuleProvider()
    if name == "json":
        return JsonFileRuleProvider(settings.rules_file)
    if name == "db":
        repository = _get_rule_repository()
        # Without a configured database the rules file is used directly.
        return repository if repository is not None else JsonFileRuleProvider(settings.rules_file)
    raise ValueError("RULE_PROVIDER must be 'db', 'json' or 'mock'")


@lru_cache
def _http_sut_provider(url: str, timeout: float, cache_ttl: float):
    """Process-wide instance so the cache survives across requests."""
    provider = HttpSutRuleProvider(url, timeout)
    return CachingSutRuleProvider(provider, cache_ttl) if cache_ttl > 0 else provider


def _sut_provider():
    settings = get_settings()
    if not settings.sut_service_enabled:
        return None
    provider = settings.sut_service_provider.lower()
    if provider == "mock":
        return MockSutRuleProvider()
    if provider == "http":
        return _http_sut_provider(
            settings.sut_service_url,
            settings.sut_service_timeout,
            settings.sut_service_cache_ttl,
        )
    raise ValueError("SUT_SERVICE_PROVIDER must be either 'http' or 'mock'")


def get_audit_use_case() -> AuditPrescriptionUseCase:
    return AuditPrescriptionUseCase(
        _rule_provider(),
        sut_provider=_sut_provider(),
        sut_fail_open=get_settings().sut_service_fail_open,
        repository=_get_repository(),
    )


def get_batch_audit_use_case() -> BatchAuditUseCase:
    return BatchAuditUseCase(
        _rule_provider(),
        sut_provider=_sut_provider(),
        sut_fail_open=get_settings().sut_service_fail_open,
        repository=_get_repository(),
    )


def get_upload_audit_use_case() -> UploadAuditUseCase:
    return UploadAuditUseCase(get_batch_audit_use_case())


def get_audit_history_use_case() -> AuditHistoryUseCase:
    repository = _get_repository()
    if repository is None:
        raise AuditStorageError("Audit history is not available")
    return AuditHistoryUseCase(repository)
