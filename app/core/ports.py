from typing import Protocol, Sequence

from app.core.models import (
    AuditReport,
    AuditSessionDetail,
    AuditSessionSummary,
    Prescription,
    RuleDefinition,
)


class RuleProviderPort(Protocol):
    def get_rules(self) -> Sequence[RuleDefinition]:
        """Return the active rule definitions."""
        ...


class SutRuleProviderPort(Protocol):
    def get_sut_rules(self) -> Sequence[RuleDefinition]:
        """Return SUT (Saglik Uygulama Tebligi) rules; raise SutServiceError on failure."""
        ...


class PrescriptionParserPort(Protocol):
    def parse(self, content: bytes) -> Sequence[Prescription]:
        """Parse raw file content into prescriptions; raise ValueError if malformed."""
        ...


class AuditRepositoryPort(Protocol):
    """Persistence of audit sessions (results only, never patient data)."""

    def save(
        self, source: str, file_format: str | None, reports: Sequence[AuditReport]
    ) -> AuditSessionSummary:
        """Store one audit session; raise AuditStorageError on failure."""
        ...

    def list_sessions(self, limit: int = 50, offset: int = 0) -> Sequence[AuditSessionSummary]:
        """Newest first; raise AuditStorageError on failure."""
        ...

    def get_session(self, audit_id: str) -> AuditSessionDetail | None:
        """Return the session with its reports, or None if unknown."""
        ...
