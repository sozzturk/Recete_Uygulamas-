from app.application.use_cases import (
    AuditPrescriptionUseCase,
    BatchAuditUseCase,
    UploadAuditUseCase,
)
from app.config import get_settings
from app.infrastructure.rule_providers import JsonFileRuleProvider, MockRuleProvider


def _rule_provider():
    settings = get_settings()
    if settings.rule_provider.lower() == "mock":
        return MockRuleProvider()
    if settings.rule_provider.lower() == "json":
        return JsonFileRuleProvider(settings.rules_file)
    raise ValueError("RULE_PROVIDER must be either 'json' or 'mock'")


def get_audit_use_case() -> AuditPrescriptionUseCase:
    return AuditPrescriptionUseCase(_rule_provider())


def get_batch_audit_use_case() -> BatchAuditUseCase:
    return BatchAuditUseCase(_rule_provider())


def get_upload_audit_use_case() -> UploadAuditUseCase:
    return UploadAuditUseCase(BatchAuditUseCase(_rule_provider()))
