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
MAX_AGE_DAYS = "max_age_days"
ANY_PREFIX_IN = "any_prefix_in"
_CONTEXT_OPERATORS = (UNIQUE_BY, NOT_IN_FUTURE, MAX_AGE_DAYS)
SEVERITIES = ("error", "warning")


def _has_value(actual: Any) -> bool:
    if actual is None:
        return False
    if isinstance(actual, (tuple, list, set, frozenset, dict)):
        return len(actual) > 0
    return str(actual).strip() != ""


def _normalize_code(code: Any) -> str:
    return str(code).replace(" ", "").upper()


def _any_prefix(actual: Any, prefixes: Any) -> bool:
    if actual is None:
        return False
    if isinstance(actual, str) or not isinstance(prefixes, (list, tuple)):
        raise TypeError("any_prefix_in needs a collection field and a list of prefixes")
    wanted = tuple(_normalize_code(prefix) for prefix in prefixes)
    return any(_normalize_code(value).startswith(wanted) for value in actual)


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
      - ``max_age_days``: a date field must be at most ``expected`` days before today
        (validity period; future dates pass, ``not_in_future`` covers them).
      - ``any_prefix_in``: at least one value of a collection field (e.g. ICD
        ``diagnosis_codes``) must start with one of the prefixes in ``expected``.
      - ``lte_if_present``: like ``lte`` but a missing value passes (pair with ``exists``).

    ``RuleDefinition.item_codes`` scopes a rule to specific drug codes (see its docs).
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
        "exists": lambda actual, expected: _has_value(actual) is bool(expected),
        "lte_if_present": lambda actual, expected: actual is None or actual <= expected,
        ANY_PREFIX_IN: lambda actual, expected: _any_prefix(actual, expected),
    }

    _TARGETS = ("prescription", "item")

    @classmethod
    def validate_rule(cls, rule: RuleDefinition) -> None:
        """Raise ValueError if the engine cannot execute ``rule`` (useful for untrusted rules)."""
        if rule.target not in cls._TARGETS:
            raise ValueError(f"Unsupported rule target: {rule.target}")
        if rule.severity not in SEVERITIES:
            raise ValueError(f"Unsupported rule severity: {rule.severity}")
        if rule.operator not in (*cls._OPERATORS, *_CONTEXT_OPERATORS):
            raise ValueError(f"Unsupported rule operator: {rule.operator}")
        if rule.operator == MAX_AGE_DAYS and (
            isinstance(rule.expected, bool) or not isinstance(rule.expected, int) or rule.expected < 0
        ):
            raise ValueError(f"Operator '{MAX_AGE_DAYS}' needs a non-negative integer")
        if rule.operator == ANY_PREFIX_IN and not (
            isinstance(rule.expected, (list, tuple))
            and rule.expected
            and all(isinstance(prefix, str) and prefix for prefix in rule.expected)
        ):
            raise ValueError(f"Operator '{ANY_PREFIX_IN}' needs a non-empty list of prefixes")
        if rule.item_codes is not None and not all(
            isinstance(code, str) and code for code in rule.item_codes
        ):
            raise ValueError("item_codes must contain non-empty strings")

    def __init__(self, today: Callable[[], date] = date.today):
        self._today = today

    def evaluate(
        self, prescription: Prescription, rules: Iterable[RuleDefinition]
    ) -> AuditReport:
        findings: list[AuditFinding] = []
        for rule in rules:
            if not rule.enabled:
                continue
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
        if rule.item_codes is not None and not any(
            item.item_code in rule.item_codes for item in prescription.items
        ):
            return []  # rule is not triggered: no in-scope item on this prescription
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
            if (rule.item_codes is None or item.item_code in rule.item_codes)
            and not self._matches(item, rule)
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
        if rule.operator == MAX_AGE_DAYS:
            return self._within_age(actual, rule)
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

    def _within_age(self, actual: Any, rule: RuleDefinition) -> bool:
        if actual is None:
            return False
        if not isinstance(actual, date) or not isinstance(rule.expected, int):
            raise ValueError(
                f"Incompatible value for rule '{rule.rule_id}' and operator '{rule.operator}'"
            )
        return (self._today() - actual).days <= rule.expected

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
