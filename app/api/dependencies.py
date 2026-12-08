from functools import lru_cache

from app.application.use_cases import (
    AuditPrescriptionUseCase,
    BatchAuditUseCase,
    UploadAuditUseCase,
)
from app.config import get_settings
from app.infrastructure.sut_providers import (
    CachingSutRuleProvider,
    HttpSutRuleProvider,
    MockSutRuleProvider,
)
from app.infrastructure.rule_providers import JsonFileRuleProvider, MockRuleProvider


def _rule_provider():
    settings = get_settings()
    if settings.rule_provider.lower() == "mock":
        return MockRuleProvider()
    if settings.rule_provider.lower() == "json":
        return JsonFileRuleProvider(settings.rules_file)
    raise ValueError("RULE_PROVIDER must be either 'json' or 'mock'")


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
    return AuditPrescriptionUseCase(_rule_provider(), sut_provider=_sut_provider(), sut_fail_open=get_settings().sut_service_fail_open)


def get_batch_audit_use_case() -> BatchAuditUseCase:
    return BatchAuditUseCase(_rule_provider(), sut_provider=_sut_provider(), sut_fail_open=get_settings().sut_service_fail_open)


def get_upload_audit_use_case() -> UploadAuditUseCase:
    return UploadAuditUseCase(BatchAuditUseCase(_rule_provider(), sut_provider=_sut_provider(), sut_fail_open=get_settings().sut_service_fail_open))
