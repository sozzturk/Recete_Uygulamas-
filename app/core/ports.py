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


class RuleRepositoryPort(Protocol):
    """Stored local rules: a RuleProviderPort (``get_rules``) plus management operations.

    Instances can be passed anywhere a ``RuleProviderPort`` is expected. Only local rules
    (``source == "local"``) are stored; SUT service rules always come from the SUT service.
    Failures raise RuleStorageError, invalid rules raise ValueError.
    """

    def get_rules(self) -> Sequence[RuleDefinition]:
        """Enabled rules in evaluation order (the RuleProviderPort contract)."""
        ...

    def list_rules(self) -> Sequence[RuleDefinition]:
        """All rules including disabled ones, in evaluation order."""
        ...

    def get_rule(self, rule_id: str) -> RuleDefinition | None: ...

    def upsert_rule(self, rule: RuleDefinition) -> None:
        """Insert a new rule (appended last) or update an existing one in place."""
        ...

    def set_enabled(self, rule_id: str, enabled: bool) -> bool:
        """Enable/disable a rule; False if the rule does not exist."""
        ...

    def delete_rule(self, rule_id: str) -> bool:
        """Remove a rule; False if it does not exist."""
        ...

    def seed_missing(self, rules: Sequence[RuleDefinition]) -> int:
        """Insert rules whose rule_id is not stored yet; never overwrite. Returns inserted count."""
        ...
