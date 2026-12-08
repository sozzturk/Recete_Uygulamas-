from dataclasses import dataclass, field
from datetime import date
from typing import Any


@dataclass(frozen=True)
class PrescriptionItem:
    item_code: str | None
    item_name: str
    quantity: float
    dosage: str | None = None


@dataclass(frozen=True)
class Prescription:
    prescription_id: str
    patient_id: str
    prescribed_at: date
    items: tuple[PrescriptionItem, ...]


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
    source: str = "local"  # origin of the rule, e.g. "local" or "sut"


@dataclass(frozen=True)
class AuditFinding:
    rule_id: str
    severity: str
    message: str
    field: str
    item_code: str | None = None
    source: str = "local"


@dataclass(frozen=True)
class AuditReport:
    prescription_id: str
    findings: tuple[AuditFinding, ...] = field(default_factory=tuple)

    @property
    def passed(self) -> bool:
        return not any(finding.severity == "error" for finding in self.findings)
