from collections import Counter
from collections.abc import Callable, Iterable
from datetime import date
from typing import Any

from app.core.models import (
    AuditFinding,
    AuditReport,
    Prescription,
    RuleDefinition,
)

# Operators that need the whole prescription (not a single field value).
UNIQUE_BY = "unique_by"
NOT_IN_FUTURE = "not_in_future"


class RuleEngine:
    """Evaluates declarative rules against a prescription.

    Rule targets:
      - ``prescription``: ``field`` is read from the prescription.
      - ``item``: the rule is applied to every prescription item.

    Special operators:
      - ``not_in_future``: a date field must not be later than today.
      - ``unique_by``: (target ``prescription``, field ``items``) items must not
        share the same value of the attribute named by ``expected``
        (e.g. ``item_code``). One finding is produced per duplicated value.
    """

    _OPERATORS: dict[str, Callable[[Any, Any], bool]] = {
        "eq": lambda actual, expected: actual == expected,
        "ne": lambda actual, expected: actual != expected,
        "gt": lambda actual, expected: actual is not None and actual > expected,
        "gte": lambda actual, expected: actual is not None and actual >= expected,
        "lt": lambda actual, expected: actual is not None and actual < expected,
        "lte": lambda actual, expected: actual is not None and actual <= expected,
        "in": lambda actual, expected: actual in expected,
        "not_in": lambda actual, expected: actual not in expected,
        "exists": lambda actual, expected: (
            actual is not None and str(actual).strip() != ""
        )
        is bool(expected),
    }

    _TARGETS = ("prescription", "item")

    @classmethod
    def validate_rule(cls, rule: RuleDefinition) -> None:
        """Raise ValueError if the engine cannot execute ``rule`` (useful for untrusted rules)."""
        if rule.target not in cls._TARGETS:
            raise ValueError(f"Unsupported rule target: {rule.target}")
        if rule.operator not in (*cls._OPERATORS, UNIQUE_BY, NOT_IN_FUTURE):
            raise ValueError(f"Unsupported rule operator: {rule.operator}")

    def __init__(self, today: Callable[[], date] = date.today):
        self._today = today

    def evaluate(
        self, prescription: Prescription, rules: Iterable[RuleDefinition]
    ) -> AuditReport:
        findings: list[AuditFinding] = []
        for rule in rules:
            if rule.target == "prescription":
                findings.extend(self._evaluate_prescription_rule(prescription, rule))
            elif rule.target == "item":
                findings.extend(self._evaluate_item_rule(prescription, rule))
            else:
                raise ValueError(f"Unsupported rule target: {rule.target}")
        return AuditReport(
            prescription_id=prescription.prescription_id, findings=tuple(findings)
        )

    def _evaluate_prescription_rule(
        self, prescription: Prescription, rule: RuleDefinition
    ) -> list[AuditFinding]:
        if rule.operator == UNIQUE_BY:
            return self._duplicate_findings(prescription, rule)
        if not self._matches(prescription, rule):
            return [self._finding(rule)]
        return []

    def _evaluate_item_rule(
        self, prescription: Prescription, rule: RuleDefinition
    ) -> list[AuditFinding]:
        if rule.operator == UNIQUE_BY:
            raise ValueError(f"Operator '{UNIQUE_BY}' requires target 'prescription'")
        return [
            self._finding(rule, item.item_code)
            for item in prescription.items
            if not self._matches(item, rule)
        ]

    def _duplicate_findings(
        self, prescription: Prescription, rule: RuleDefinition
    ) -> list[AuditFinding]:
        key_attr = rule.expected
        if rule.field != "items" or not isinstance(key_attr, str):
            raise ValueError(
                f"Rule '{rule.rule_id}': '{UNIQUE_BY}' needs field 'items' "
                "and an attribute name as expected value"
            )
        keys = [getattr(item, key_attr, None) for item in prescription.items]
        counts = Counter(key for key in keys if key not in (None, ""))
        return [
            self._finding(rule, key if key_attr == "item_code" else None)
            for key, count in counts.items()
            if count > 1
        ]

    def _matches(self, subject: object, rule: RuleDefinition) -> bool:
        actual = getattr(subject, rule.field, None)
        if rule.operator == NOT_IN_FUTURE:
            return self._not_in_future(actual, rule)
        operator = self._OPERATORS.get(rule.operator)
        if operator is None:
            raise ValueError(f"Unsupported rule operator: {rule.operator}")
        try:
            return operator(actual, rule.expected)
        except TypeError as exc:
            raise ValueError(
                f"Incompatible value for rule '{rule.rule_id}' and operator '{rule.operator}'"
            ) from exc

    def _not_in_future(self, actual: Any, rule: RuleDefinition) -> bool:
        if actual is None:
            return False
        if not isinstance(actual, date):
            raise ValueError(
                f"Incompatible value for rule '{rule.rule_id}' and operator '{rule.operator}'"
            )
        return actual <= self._today()

    @staticmethod
    def _finding(rule: RuleDefinition, item_code: str | None = None) -> AuditFinding:
        return AuditFinding(
            rule_id=rule.rule_id,
            severity=rule.severity,
            message=rule.message,
            field=rule.field,
            item_code=item_code,
            source=rule.source,
        )
