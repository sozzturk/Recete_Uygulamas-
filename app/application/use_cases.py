import logging
from collections.abc import Sequence
from dataclasses import dataclass, replace

from app.core.errors import AuditStorageError, SutServiceError
from app.core.models import (
    SOURCE_SUT_SERVICE,
    AuditCounts,
    AuditFinding,
    AuditReport,
    AuditSessionDetail,
    AuditSessionSummary,
    Prescription,
    RuleDefinition,
)
from app.core.ports import (
    AuditRepositoryPort,
    PrescriptionParserPort,
    RuleProviderPort,
    RuleRepositoryPort,
    SutRuleProviderPort,
)
from app.core.rule_engine import RuleEngine

logger = logging.getLogger(__name__)

SUT_UNAVAILABLE_FINDING = AuditFinding(
    rule_id="sut-service-unavailable",
    severity="warning",
    message="SUT servisine ulasilamadi; SUT kurallari bu denetimde uygulanamadi.",
    field="sut",
    source=SOURCE_SUT_SERVICE,
)


def _collect_rules(
    rule_provider: RuleProviderPort,
    sut_provider: SutRuleProviderPort | None,
    fail_open: bool = False,
) -> tuple[list[RuleDefinition], bool]:
    """Return (rules, sut_degraded): local rules plus SUT rules.

    A SUT failure raises SutServiceError, unless ``fail_open`` is set: then the audit
    continues with local rules only and ``sut_degraded`` is True so the caller can flag
    every report (never a silent pass).
    """
    rules = list(rule_provider.get_rules())
    if sut_provider is None:
        return rules, False
    try:
        rules.extend(sut_provider.get_sut_rules())
    except SutServiceError:
        if not fail_open:
            raise
        return rules, True
    return rules, False


def _record(
    repository: AuditRepositoryPort | None,
    source: str,
    file_format: str | None,
    reports: Sequence[AuditReport],
) -> str | None:
    """Persist an audit session and return its id.

    A storage failure never fails the audit itself: the result is still returned to the caller
    (audit_id is then None) and only a generic warning is logged (no prescription data).
    """
    if repository is None or not reports:
        return None
    try:
        return repository.save(source, file_format, reports).audit_id
    except AuditStorageError:
        logger.warning("Audit result could not be saved to the history store")
        return None


def _flag_degraded(report: AuditReport, degraded: bool) -> AuditReport:
    if not degraded:
        return report
    return replace(report, findings=(*report.findings, SUT_UNAVAILABLE_FINDING))


class AuditPrescriptionUseCase:
    def __init__(
        self,
        rule_provider: RuleProviderPort,
        rule_engine: RuleEngine | None = None,
        sut_provider: SutRuleProviderPort | None = None,
        sut_fail_open: bool = False,
        repository: AuditRepositoryPort | None = None,
    ):
        self._rule_provider = rule_provider
        self._rule_engine = rule_engine or RuleEngine()
        self._sut_provider = sut_provider
        self._sut_fail_open = sut_fail_open
        self._repository = repository
        self.last_audit_id: str | None = None  # id of the session saved by the last execute()

    def execute(self, prescription: Prescription) -> AuditReport:
        rules, degraded = _collect_rules(self._rule_provider, self._sut_provider, self._sut_fail_open)
        report = _flag_degraded(self._rule_engine.evaluate(prescription, rules), degraded)
        self.last_audit_id = _record(self._repository, "single", None, [report])
        return report


class BatchAuditUseCase:
    def __init__(
        self,
        rule_provider: RuleProviderPort,
        rule_engine: RuleEngine | None = None,
        sut_provider: SutRuleProviderPort | None = None,
        sut_fail_open: bool = False,
        repository: AuditRepositoryPort | None = None,
    ):
        self._rule_provider = rule_provider
        self._rule_engine = rule_engine or RuleEngine()
        self._sut_provider = sut_provider
        self._sut_fail_open = sut_fail_open
        self._repository = repository
        self.last_audit_id: str | None = None

    def execute(
        self,
        prescriptions: Sequence[Prescription],
        *,
        source: str = "batch",
        file_format: str | None = None,
    ) -> list[AuditReport]:
        rules, degraded = _collect_rules(self._rule_provider, self._sut_provider, self._sut_fail_open)
        reports = [
            _flag_degraded(self._rule_engine.evaluate(prescription, rules), degraded)
            for prescription in prescriptions
        ]
        self.last_audit_id = _record(self._repository, source, file_format, reports)
        return reports


@dataclass(frozen=True)
class PrescriptionAuditSummary:
    prescription_id: str
    passed: bool
    findings: tuple[AuditFinding, ...]


@dataclass(frozen=True)
class BatchAuditSummary:
    """Aggregate counts for a batch audit.

    ``passed_prescriptions`` = no ``error`` finding (warnings do not fail a prescription).
    ``error_prescriptions`` / ``warning_prescriptions`` count prescriptions having at least
    one finding of that severity, so a prescription may appear in both.
    """

    total_prescriptions: int
    passed_prescriptions: int
    error_prescriptions: int
    warning_prescriptions: int
    prescriptions: tuple[PrescriptionAuditSummary, ...]
    audit_id: str | None = None  # id of the saved history session (None if not saved)

    @classmethod
    def from_reports(
        cls, reports: Sequence[AuditReport], audit_id: str | None = None
    ) -> "BatchAuditSummary":
        counts = AuditCounts.from_reports(reports)
        return cls(
            total_prescriptions=counts.total_prescriptions,
            passed_prescriptions=counts.passed_prescriptions,
            error_prescriptions=counts.error_prescriptions,
            warning_prescriptions=counts.warning_prescriptions,
            prescriptions=tuple(
                PrescriptionAuditSummary(r.prescription_id, r.passed, r.findings)
                for r in reports
            ),
            audit_id=audit_id,
        )


class InvalidPrescriptionFileError(ValueError):
    """Uploaded content could not be parsed into prescriptions."""


class UploadAuditUseCase:
    """Parses uploaded file content, audits every prescription and summarizes the result."""

    def __init__(self, batch_use_case: BatchAuditUseCase):
        self._batch_use_case = batch_use_case

    def execute(
        self, content: bytes, parser: PrescriptionParserPort, file_format: str | None = None
    ) -> BatchAuditSummary:
        try:
            prescriptions = parser.parse(content)
        except ValueError:  # message deliberately dropped: it may echo patient data
            raise InvalidPrescriptionFileError("Malformed prescription file") from None
        if not prescriptions:
            raise InvalidPrescriptionFileError("File contains no prescriptions")
        reports = self._batch_use_case.execute(prescriptions, source="upload", file_format=file_format)
        return BatchAuditSummary.from_reports(reports, self._batch_use_case.last_audit_id)


class AuditNotFoundError(LookupError):
    """No stored audit session has the requested id."""


class AuditHistoryUseCase:
    """Read side of the audit history: list sessions and fetch one with its findings."""

    MAX_LIMIT = 200

    def __init__(self, repository: AuditRepositoryPort):
        self._repository = repository

    def list_sessions(self, limit: int = 50, offset: int = 0) -> list[AuditSessionSummary]:
        limit = max(1, min(limit, self.MAX_LIMIT))
        return list(self._repository.list_sessions(limit=limit, offset=max(0, offset)))

    def get_session(self, audit_id: str) -> AuditSessionDetail:
        detail = self._repository.get_session(audit_id)
        if detail is None:
            raise AuditNotFoundError("Audit not found")
        return detail


class SeedDefaultRulesUseCase:
    """Copies default local rules into the rule store without overwriting anything.

    Only rule_ids that are not stored yet are inserted, so rules edited or disabled in the
    store keep their state across restarts. (A *deleted* default rule is seeded again on the next
    start - disable a rule instead of deleting it.)
    """

    def __init__(self, defaults: RuleProviderPort, repository: RuleRepositoryPort):
        self._defaults = defaults
        self._repository = repository

    def execute(self) -> int:
        return self._repository.seed_missing(list(self._defaults.get_rules()))
