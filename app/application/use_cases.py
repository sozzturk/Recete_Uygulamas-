from collections.abc import Sequence
from dataclasses import dataclass, replace

from app.core.errors import SutServiceError
from app.core.models import SOURCE_SUT_SERVICE, AuditFinding, AuditReport, Prescription, RuleDefinition
from app.core.ports import PrescriptionParserPort, RuleProviderPort, SutRuleProviderPort
from app.core.rule_engine import RuleEngine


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
    ):
        self._rule_provider = rule_provider
        self._rule_engine = rule_engine or RuleEngine()
        self._sut_provider = sut_provider
        self._sut_fail_open = sut_fail_open

    def execute(self, prescription: Prescription) -> AuditReport:
        rules, degraded = _collect_rules(self._rule_provider, self._sut_provider, self._sut_fail_open)
        return _flag_degraded(self._rule_engine.evaluate(prescription, rules), degraded)


class BatchAuditUseCase:
    def __init__(
        self,
        rule_provider: RuleProviderPort,
        rule_engine: RuleEngine | None = None,
        sut_provider: SutRuleProviderPort | None = None,
        sut_fail_open: bool = False,
    ):
        self._rule_provider = rule_provider
        self._rule_engine = rule_engine or RuleEngine()
        self._sut_provider = sut_provider
        self._sut_fail_open = sut_fail_open

    def execute(self, prescriptions: Sequence[Prescription]) -> list[AuditReport]:
        rules, degraded = _collect_rules(self._rule_provider, self._sut_provider, self._sut_fail_open)
        return [
            _flag_degraded(self._rule_engine.evaluate(prescription, rules), degraded)
            for prescription in prescriptions
        ]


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
