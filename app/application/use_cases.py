from collections.abc import Sequence
from dataclasses import dataclass

from app.core.models import AuditFinding, AuditReport, Prescription
from app.core.ports import PrescriptionParserPort, RuleProviderPort
from app.core.rule_engine import RuleEngine


class AuditPrescriptionUseCase:
    def __init__(self, rule_provider: RuleProviderPort, rule_engine: RuleEngine | None = None):
        self._rule_provider = rule_provider
        self._rule_engine = rule_engine or RuleEngine()

    def execute(self, prescription: Prescription) -> AuditReport:
        return self._rule_engine.evaluate(prescription, self._rule_provider.get_rules())


class BatchAuditUseCase:
    def __init__(self, rule_provider: RuleProviderPort, rule_engine: RuleEngine | None = None):
        self._rule_provider = rule_provider
        self._rule_engine = rule_engine or RuleEngine()

    def execute(self, prescriptions: Sequence[Prescription]) -> list[AuditReport]:
        rules = self._rule_provider.get_rules()
        return [self._rule_engine.evaluate(prescription, rules) for prescription in prescriptions]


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

    @classmethod
    def from_reports(cls, reports: Sequence[AuditReport]) -> "BatchAuditSummary":
        def has(report: AuditReport, severity: str) -> bool:
            return any(f.severity == severity for f in report.findings)

        return cls(
            total_prescriptions=len(reports),
            passed_prescriptions=sum(report.passed for report in reports),
            error_prescriptions=sum(has(r, "error") for r in reports),
            warning_prescriptions=sum(has(r, "warning") for r in reports),
            prescriptions=tuple(
                PrescriptionAuditSummary(r.prescription_id, r.passed, r.findings)
                for r in reports
            ),
        )


class InvalidPrescriptionFileError(ValueError):
    """Uploaded content could not be parsed into prescriptions."""


class UploadAuditUseCase:
    """Parses uploaded file content, audits every prescription and summarizes the result."""

    def __init__(self, batch_use_case: BatchAuditUseCase):
        self._batch_use_case = batch_use_case

    def execute(self, content: bytes, parser: PrescriptionParserPort) -> BatchAuditSummary:
        try:
            prescriptions = parser.parse(content)
        except ValueError:  # message deliberately dropped: it may echo patient data
            raise InvalidPrescriptionFileError("Malformed prescription file") from None
        if not prescriptions:
            raise InvalidPrescriptionFileError("File contains no prescriptions")
        return BatchAuditSummary.from_reports(self._batch_use_case.execute(prescriptions))
