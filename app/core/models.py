from dataclasses import dataclass, field
from collections.abc import Sequence
from datetime import date, datetime
from typing import Any

SOURCE_LOCAL = "local"
SOURCE_SUT_SERVICE = "sut_service"



@dataclass(frozen=True)
class PrescriptionItem:
    item_code: str | None
    item_name: str
    quantity: float
    dosage: str | None = None
    daily_dose: float | None = None  # units taken per day
    usage_days: int | None = None  # intended duration of use, in days

    @property
    def total_dose(self) -> float | None:
        """Total units over the treatment (daily_dose x usage_days); None if either is missing."""
        if self.daily_dose is None or self.usage_days is None:
            return None
        return self.daily_dose * self.usage_days


@dataclass(frozen=True)
class Prescription:
    prescription_id: str
    patient_id: str
    prescribed_at: date
    items: tuple[PrescriptionItem, ...]
    diagnosis_codes: tuple[str, ...] = ()  # ICD codes
    report_code: str | None = None  # medical report (rapor) code
    has_report: bool = False  # True when a report exists (implied by report_code)

    def __post_init__(self) -> None:
        if self.report_code and not self.has_report:
            object.__setattr__(self, "has_report", True)


@dataclass(frozen=True)
class RuleDefinition:
    rule_id: str
    description: str
    target: str
    field: str
    operator: str
    expected: Any
    severity: str
    message: str
    source: str = SOURCE_LOCAL  # SOURCE_LOCAL or SOURCE_SUT_SERVICE
    # Scope: item rules run only for these item codes; prescription rules run only when the
    # prescription contains at least one of them. None = applies to everything.
    item_codes: tuple[str, ...] | None = None
    enabled: bool = True  # disabled rules are skipped (managed in the rule store)

    def __post_init__(self) -> None:
        if self.item_codes is not None:
            object.__setattr__(self, "item_codes", tuple(self.item_codes))


@dataclass(frozen=True)
class AuditFinding:
    rule_id: str
    severity: str
    message: str
    field: str
    item_code: str | None = None
    source: str = SOURCE_LOCAL


@dataclass(frozen=True)
class AuditReport:
    prescription_id: str
    findings: tuple[AuditFinding, ...] = field(default_factory=tuple)

    @property
    def passed(self) -> bool:
        return not any(finding.severity == "error" for finding in self.findings)


# ----------------------------------------------------------------------------- audit history
# Privacy: these models deliberately have no patient fields (national ID, name, phone, patient id)
# and no uploaded file names. They are built from AuditReport, which carries none either.
AUDIT_SOURCES = ("single", "batch", "upload")


@dataclass(frozen=True)
class AuditCounts:
    total_prescriptions: int
    passed_prescriptions: int  # no "error" finding
    error_prescriptions: int  # at least one "error" finding
    warning_prescriptions: int  # at least one "warning" finding

    @classmethod
    def from_reports(cls, reports: Sequence[AuditReport]) -> "AuditCounts":
        def has(report: AuditReport, severity: str) -> bool:
            return any(f.severity == severity for f in report.findings)

        return cls(
            total_prescriptions=len(reports),
            passed_prescriptions=sum(r.passed for r in reports),
            error_prescriptions=sum(has(r, "error") for r in reports),
            warning_prescriptions=sum(has(r, "warning") for r in reports),
        )


@dataclass(frozen=True)
class AuditSessionSummary:
    audit_id: str
    created_at: datetime  # timezone-aware, UTC
    source: str  # one of AUDIT_SOURCES
    file_format: str | None  # "standard" / "export" for uploads, otherwise None
    counts: AuditCounts


@dataclass(frozen=True)
class AuditSessionDetail:
    summary: AuditSessionSummary
    reports: tuple[AuditReport, ...] = field(default_factory=tuple)
