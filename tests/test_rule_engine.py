from datetime import date

from app.core.models import Prescription, PrescriptionItem, RuleDefinition
from app.core.rule_engine import RuleEngine


def test_engine_reports_failed_item_rule_and_passes_valid_item():
    prescription = Prescription(
        prescription_id="rx-1",
        patient_id="patient-1",
        prescribed_at=date(2026, 1, 1),
        items=(
            PrescriptionItem("drug-1", "İlaç", 1),
            PrescriptionItem("drug-2", "İlaç 2", 0),
        ),
    )
    rule = RuleDefinition(
        rule_id="positive",
        description="quantity is positive",
        target="item",
        field="quantity",
        operator="gt",
        expected=0,
        severity="error",
        message="Miktar pozitif olmalı",
    )

    report = RuleEngine().evaluate(prescription, [rule])

    assert not report.passed
    assert len(report.findings) == 1
    assert report.findings[0].item_code == "drug-2"


def test_engine_rejects_unknown_operator():
    prescription = Prescription("rx-1", "p-1", date(2026, 1, 1), ())
    rule = RuleDefinition("r", "desc", "prescription", "patient_id", "approx", None, "error", "bad")

    try:
        RuleEngine().evaluate(prescription, [rule])
    except ValueError as exc:
        assert "operator" in str(exc)
    else:
        raise AssertionError("Expected unsupported operator to fail")


# --- Realistic pharmacy rules -------------------------------------------------

import json
from pathlib import Path

import pytest

from app.infrastructure.rule_providers import JsonFileRuleProvider

TODAY = date(2026, 6, 15)
SAMPLE_RULES = Path(__file__).resolve().parents[1] / "data" / "sample_rules.json"


def _engine() -> RuleEngine:
    return RuleEngine(today=lambda: TODAY)


def _rx(items, prescribed_at=date(2026, 6, 1), patient_id="p-1", prescription_id="rx-1"):
    return Prescription(prescription_id, patient_id, prescribed_at, tuple(items))


def _ids(report):
    return [f.rule_id for f in report.findings]


@pytest.fixture
def rules():
    return JsonFileRuleProvider(SAMPLE_RULES).get_rules()


def test_valid_prescription_passes_all_sample_rules(rules):
    report = _engine().evaluate(_rx([PrescriptionItem("A", "Aspirin", 2)]), rules)
    assert report.findings == ()
    assert report.passed


@pytest.mark.parametrize("quantity", [0, -1])
def test_non_positive_quantity_fails(rules, quantity):
    report = _engine().evaluate(_rx([PrescriptionItem("A", "Aspirin", quantity)]), rules)
    assert "positive-quantity" in _ids(report)
    assert not report.passed


def test_missing_required_fields_are_reported(rules):
    report = _engine().evaluate(
        _rx([PrescriptionItem(None, "  ", 1)], patient_id=""), rules
    )
    ids = _ids(report)
    assert {"required-patient-id", "required-item-code", "required-item-name"} <= set(ids)


def test_future_prescription_date_fails(rules):
    report = _engine().evaluate(
        _rx([PrescriptionItem("A", "Aspirin", 1)], prescribed_at=date(2026, 6, 16)), rules
    )
    assert _ids(report) == ["no-future-prescription-date"]


def test_today_prescription_date_is_allowed(rules):
    report = _engine().evaluate(
        _rx([PrescriptionItem("A", "Aspirin", 1)], prescribed_at=TODAY), rules
    )
    assert report.findings == ()


def test_quantity_above_max_fails_only_for_offending_item(rules):
    report = _engine().evaluate(
        _rx([PrescriptionItem("A", "Aspirin", 20), PrescriptionItem("B", "Parol", 21)]),
        rules,
    )
    assert _ids(report) == ["max-item-quantity"]
    assert report.findings[0].item_code == "B"


def test_duplicate_items_reported_once_per_code_as_warning(rules):
    report = _engine().evaluate(
        _rx(
            [
                PrescriptionItem("A", "Aspirin", 1),
                PrescriptionItem("A", "Aspirin", 1),
                PrescriptionItem("A", "Aspirin", 1),
                PrescriptionItem("B", "Parol", 1),
            ]
        ),
        rules,
    )
    assert _ids(report) == ["duplicate-item"]
    assert report.findings[0].item_code == "A"
    assert report.findings[0].severity == "warning"
    assert report.passed  # warnings do not fail the audit


def test_missing_item_codes_are_not_treated_as_duplicates():
    rule = RuleDefinition(
        "dup", "d", "prescription", "items", "unique_by", "item_code", "warning", "m"
    )
    report = _engine().evaluate(
        _rx([PrescriptionItem(None, "X", 1), PrescriptionItem(None, "Y", 1)]), [rule]
    )
    assert report.findings == ()


def test_unique_by_requires_prescription_target():
    rule = RuleDefinition("dup", "d", "item", "items", "unique_by", "item_code", "error", "m")
    with pytest.raises(ValueError):
        _engine().evaluate(_rx([PrescriptionItem("A", "A", 1)]), [rule])


def test_not_in_future_rejects_non_date_value():
    rule = RuleDefinition(
        "d", "d", "prescription", "patient_id", "not_in_future", True, "error", "m"
    )
    with pytest.raises(ValueError):
        _engine().evaluate(_rx([]), [rule])
