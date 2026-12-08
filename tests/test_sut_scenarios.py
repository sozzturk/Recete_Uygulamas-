"""SUT scenarios: report/ICD requirement, validity period, treatment/box limits, rule source."""

import json
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api import dependencies
from app.application.use_cases import (
    AuditPrescriptionUseCase,
    BatchAuditUseCase,
    UploadAuditUseCase,
)
from app.core.errors import SutServiceError
from app.core.models import Prescription, PrescriptionItem, RuleDefinition
from app.core.rule_engine import RuleEngine
from app.infrastructure.readers import CsvPrescriptionReader, JsonPrescriptionReader
from app.infrastructure.rule_providers import JsonFileRuleProvider
from app.infrastructure.sut_providers import MockSutRuleProvider, rule_from_sut_payload
from app.main import app

TODAY = date(2026, 6, 15)
ROOT = Path(__file__).resolve().parents[1]
LOCAL = JsonFileRuleProvider(ROOT / "data" / "sample_rules.json")
SUT = MockSutRuleProvider()


def days_ago(n: int) -> date:
    return TODAY - timedelta(days=n)


def rx(*items, age=1, diagnosis=(), report_code=None, has_report=False, rid="rx-1"):
    return Prescription(rid, "p-1", days_ago(age), tuple(items), tuple(diagnosis), report_code, has_report)


def item(code="A", quantity=1, dosage="1x1", **kwargs):
    return PrescriptionItem(code, "Ilac", quantity, dosage, **kwargs)


def audit(prescription):
    rules = [*LOCAL.get_rules(), *SUT.get_sut_rules()]
    return RuleEngine(today=lambda: TODAY).evaluate(prescription, rules)


def ids(report, source=None):
    return sorted(f.rule_id for f in report.findings if source in (None, f.source))


# ------------------------------------------------------------ a) report / ICD requirement
def test_insulin_requires_report_and_icd():
    report = audit(rx(item("INS-001")))
    assert ids(report) == ["sut-icd-required-insulin", "sut-report-required-insulin"]
    assert all(f.source == "sut_service" and f.item_code is None for f in report.findings)
    assert not report.passed


def test_insulin_passes_with_report_code_and_matching_icd():
    assert audit(rx(item("INS-001"), report_code="R-1", diagnosis=["E11.9"])).findings == ()


def test_has_report_flag_alone_satisfies_report_rule_and_icd_matching_is_lenient():
    report = audit(rx(item("INS-001"), has_report=True, diagnosis=[" e10 "]))
    assert report.findings == ()


def test_insulin_with_unrelated_icd_fails_only_icd_rule():
    report = audit(rx(item("INS-001"), report_code="R-1", diagnosis=["I10", "J45"]))
    assert ids(report) == ["sut-icd-required-insulin"]


def test_report_and_icd_rules_do_not_trigger_for_other_drugs():
    assert audit(rx(item("A"))).findings == ()


def test_prescription_without_report_code_has_no_report():
    assert rx(item()).has_report is False
    assert rx(item(), report_code="R-9").has_report is True


# ------------------------------------------------------------ b) validity period
@pytest.mark.parametrize(("age", "failing"), [(0, []), (4, []), (5, ["sut-validity-antibiotic"])])
def test_antibiotic_prescription_is_valid_for_four_days(age, failing):
    report = audit(rx(item("ABX-001", usage_days=5), age=age))
    assert ids(report) == failing
    if failing:
        assert report.findings[0].source == "sut_service"


def test_general_validity_applies_to_all_prescriptions_after_30_days():
    assert ids(audit(rx(item("A"), age=30))) == []
    assert ids(audit(rx(item("A"), age=31))) == ["sut-validity-general"]


def test_other_drugs_are_not_subject_to_antibiotic_validity():
    assert ids(audit(rx(item("A"), age=10))) == []


def test_future_date_is_not_a_validity_violation_but_a_local_one():
    report = audit(rx(item("A"), age=-1))
    assert ids(report) == ["no-future-prescription-date"]
    assert report.findings[0].source == "local"


# ------------------------------------------------------------ c) treatment duration / box / dose
def test_antibiotic_usage_days_required_and_capped():
    assert ids(audit(rx(item("ABX-001")))) == ["sut-usage-days-required-antibiotic"]
    assert ids(audit(rx(item("ABX-001", usage_days=14)))) == []
    report = audit(rx(item("ABX-001", usage_days=15)))
    assert ids(report) == ["sut-max-usage-days-antibiotic"]
    assert report.findings[0].item_code == "ABX-001"


def test_antibiotic_box_limit_is_per_period_prescription():
    assert ids(audit(rx(item("ABX-001", quantity=2, usage_days=7)))) == []
    assert ids(audit(rx(item("ABX-001", quantity=3, usage_days=7)))) == ["sut-box-limit-antibiotic"]


def test_usage_limits_do_not_apply_to_other_items_on_same_prescription():
    report = audit(rx(item("ABX-001", usage_days=15), item("A", quantity=5, usage_days=99)))
    assert [f.item_code for f in report.findings] == ["ABX-001"]


def test_total_dose_is_daily_dose_times_usage_days():
    assert item(daily_dose=3, usage_days=10).total_dose == 30
    assert item(daily_dose=3).total_dose is None
    assert item().total_dose is None


def test_analgesic_daily_and_total_dose_limits():
    assert ids(audit(rx(item("PAIN-001", daily_dose=4, usage_days=10)))) == []
    assert ids(audit(rx(item("PAIN-001", daily_dose=4, usage_days=20)))) == ["sut-max-total-dose-analgesic"]
    assert ids(audit(rx(item("PAIN-001", daily_dose=7, usage_days=2)))) == ["sut-max-daily-dose-analgesic"]
    assert ids(audit(rx(item("PAIN-001")))) == []  # unknown dose/duration: nothing to compare


# ------------------------------------------------------------ source distinction
def test_findings_distinguish_local_and_sut_service_sources():
    report = audit(rx(item("ABX-001", quantity=0, usage_days=15), age=10))
    by_source = {s: ids(report, s) for s in ("local", "sut_service")}
    assert by_source["local"] == ["positive-quantity"]
    assert by_source["sut_service"] == ["sut-max-usage-days-antibiotic", "sut-validity-antibiotic"]


def test_remote_rule_cannot_masquerade_as_local():
    payload = {
        "rule_id": "r", "description": "d", "target": "item", "field": "quantity",
        "operator": "gt", "expected": 0, "severity": "error", "message": "m", "source": "local",
    }
    assert rule_from_sut_payload(payload).source == "sut_service"


# ------------------------------------------------------------ engine / adapter validation
def _rule(**overrides):
    base = dict(rule_id="r", description="d", target="prescription", field="prescribed_at",
                operator="max_age_days", expected=4, severity="error", message="m")
    return RuleDefinition(**{**base, **overrides})


@pytest.mark.parametrize(
    "overrides",
    [
        {"expected": -1},
        {"expected": "4"},
        {"expected": True},
        {"operator": "any_prefix_in", "expected": []},
        {"operator": "any_prefix_in", "expected": "E11"},
        {"item_codes": ("",)},
    ],
)
def test_validate_rule_rejects_malformed_new_rules(overrides):
    with pytest.raises(ValueError):
        RuleEngine.validate_rule(_rule(**overrides))


def test_item_codes_list_is_normalized_to_tuple_and_local_json_scope_works(tmp_path):
    assert _rule(item_codes=["A", "B"]).item_codes == ("A", "B")
    path = tmp_path / "rules.json"
    path.write_text(json.dumps([{**_rule().__dict__, "item_codes": ["A"], "source": "local"}], default=str), encoding="utf-8")
    assert JsonFileRuleProvider(path).get_rules()[0].item_codes == ("A",)


@pytest.mark.parametrize("codes", ["A", [], [1], [""]])
def test_adapter_rejects_invalid_scope(codes):
    payload = {
        "rule_id": "r", "description": "d", "target": "item", "field": "quantity",
        "operator": "gt", "expected": 0, "severity": "error", "message": "m", "item_codes": codes,
    }
    with pytest.raises(SutServiceError):
        rule_from_sut_payload(payload)


def test_any_prefix_in_on_text_field_is_reported_as_incompatible():
    rule = _rule(field="patient_id", operator="any_prefix_in", expected=["p"])
    with pytest.raises(ValueError):
        RuleEngine().evaluate(rx(item()), [rule])


# ------------------------------------------------------------ readers: optional fields
FULL_RECORD = {
    "prescription_id": "rx-1", "patient_id": "p-1", "prescribed_at": "2026-06-14",
    "diagnosis_codes": ["E11.9", " I10 "], "report_code": "R-77",
    "items": [{"item_code": "INS-001", "item_name": "Insulin", "quantity": 1,
               "dosage": "1x2", "daily_dose": 2.5, "usage_days": 30}],
}


def test_json_reader_reads_optional_fields(tmp_path):
    path = tmp_path / "a.json"
    path.write_text(json.dumps(FULL_RECORD), encoding="utf-8")
    result = JsonPrescriptionReader().read(path)[0]
    assert result.diagnosis_codes == ("E11.9", "I10")
    assert (result.report_code, result.has_report) == ("R-77", True)
    assert (result.items[0].daily_dose, result.items[0].usage_days) == (2.5, 30)


def test_json_reader_defaults_when_optional_fields_missing(tmp_path):
    record = {k: v for k, v in FULL_RECORD.items() if k not in ("diagnosis_codes", "report_code")}
    record["items"] = [{"item_name": "X", "quantity": 1}]
    path = tmp_path / "a.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    result = JsonPrescriptionReader().read(path)[0]
    assert (result.diagnosis_codes, result.report_code, result.has_report) == ((), None, False)
    assert (result.items[0].daily_dose, result.items[0].usage_days) == (None, None)


@pytest.mark.parametrize(
    "patch",
    [
        {"diagnosis_codes": "E11"},
        {"has_report": "maybe"},
        {"items": [{"item_name": "X", "quantity": 1, "usage_days": "abc"}]},
        {"items": [{"item_name": "X", "quantity": 1, "usage_days": 1.5}]},
        {"items": [{"item_name": "X", "quantity": 1, "daily_dose": "abc"}]},
    ],
)
def test_json_reader_rejects_invalid_optional_fields(tmp_path, patch):
    path = tmp_path / "a.json"
    path.write_text(json.dumps({**FULL_RECORD, **patch}), encoding="utf-8")
    with pytest.raises(ValueError):
        JsonPrescriptionReader().read(path)


def test_json_reader_has_report_flag_without_code(tmp_path):
    path = tmp_path / "a.json"
    path.write_text(json.dumps({**FULL_RECORD, "report_code": None, "has_report": True}), encoding="utf-8")
    result = JsonPrescriptionReader().read(path)[0]
    assert (result.report_code, result.has_report) == (None, True)


CSV_HEADER = ("prescription_id,patient_id,prescribed_at,item_code,item_name,quantity,dosage,"
              "daily_dose,usage_days,diagnosis_codes,report_code,has_report\n")


def test_csv_reader_reads_optional_columns():
    content = (CSV_HEADER +
               "rx-1,p-1,2026-06-14,INS-001,Insulin,1,,2,30,E11.9;I10,R-1,\n"
               "rx-1,p-1,2026-06-14,A,Other,1,,,,E11.9;I10,R-1,\n")
    result = CsvPrescriptionReader().parse(content.encode())[0]
    assert result.diagnosis_codes == ("E11.9", "I10")
    assert (result.report_code, result.has_report) == ("R-1", True)
    assert [(i.daily_dose, i.usage_days) for i in result.items] == [(2.0, 30), (None, None)]


def test_csv_reader_without_optional_columns_still_works():
    content = ("prescription_id,patient_id,prescribed_at,item_code,item_name,quantity\n"
               "rx-1,p-1,2026-06-14,A,X,1\n")
    result = CsvPrescriptionReader().parse(content.encode())[0]
    assert (result.diagnosis_codes, result.report_code, result.has_report) == ((), None, False)


def test_csv_reader_parses_has_report_text_and_decimal_comma():
    content = (CSV_HEADER + 'rx-1,p-1,2026-06-14,A,X,1,,"1,5",3,,,evet\n')
    result = CsvPrescriptionReader().parse(content.encode())[0]
    assert result.has_report is True and result.items[0].daily_dose == 1.5


@pytest.mark.parametrize(
    "rows",
    [
        "rx-1,p-1,2026-06-14,A,X,1,,,,E11,,\nrx-1,p-1,2026-06-14,B,Y,1,,,,I10,,\n",
        "rx-1,p-1,2026-06-14,A,X,1,,,,,R-1,\nrx-1,p-1,2026-06-14,B,Y,1,,,,,R-2,\n",
        "rx-1,p-1,2026-06-14,A,X,1,,,abc,,,\n",
    ],
)
def test_csv_reader_rejects_inconsistent_or_invalid_optional_columns(rows):
    with pytest.raises(ValueError):
        CsvPrescriptionReader().parse((CSV_HEADER + rows).encode())


# ------------------------------------------------------------ end to end through API
@pytest.fixture
def client():
    def batch():
        return BatchAuditUseCase(LOCAL, RuleEngine(today=lambda: TODAY), SUT)

    app.dependency_overrides[dependencies.get_audit_use_case] = lambda: AuditPrescriptionUseCase(
        LOCAL, RuleEngine(today=lambda: TODAY), SUT
    )
    app.dependency_overrides[dependencies.get_batch_audit_use_case] = batch
    app.dependency_overrides[dependencies.get_upload_audit_use_case] = lambda: UploadAuditUseCase(batch())
    yield TestClient(app)
    app.dependency_overrides.clear()


E2E_CSV = CSV_HEADER + (
    "rx-ok,p-1,2026-06-14,INS-001,Insulin,1,1x2,2,30,E11.9,R-1,\n"
    "rx-noreport,p-2,2026-06-14,INS-001,Insulin,1,1x2,2,30,,,\n"
    "rx-abx,p-3,2026-06-09,ABX-001,Antibiotic,3,1x2,2,15,,,\n"
    "rx-plain,p-4,2026-06-14,A,Aspirin,1,1x1,,,,,\n"
)


def test_csv_upload_reports_sut_findings_with_source(client):
    response = client.post("/v1/prescriptions/upload", files={"file": ("b.csv", E2E_CSV, "text/csv")})
    assert response.status_code == 200
    body = response.json()
    assert body["total_prescriptions"] == 4
    by_id = {p["prescription_id"]: p for p in body["prescriptions"]}
    assert by_id["rx-ok"]["findings"] == []
    assert by_id["rx-plain"]["findings"] == []
    assert sorted(f["rule_id"] for f in by_id["rx-noreport"]["findings"]) == [
        "sut-icd-required-insulin", "sut-report-required-insulin"]
    assert sorted(f["rule_id"] for f in by_id["rx-abx"]["findings"]) == [
        "sut-box-limit-antibiotic", "sut-max-usage-days-antibiotic", "sut-validity-antibiotic"]
    assert {f["source"] for p in body["prescriptions"] for f in p["findings"]} == {"sut_service"}
    assert (body["passed_prescriptions"], body["error_prescriptions"]) == (2, 2)


def test_json_upload_and_check_endpoint_accept_new_fields(client):
    record = {**FULL_RECORD, "prescribed_at": "2026-06-14"}
    upload = client.post("/v1/prescriptions/upload",
                         files={"file": ("a.json", json.dumps([record]), "application/json")})
    assert upload.status_code == 200 and upload.json()["prescriptions"][0]["findings"] == []

    check = client.post("/v1/prescriptions/check", json={**record, "diagnosis_codes": ["I10"]})
    assert check.status_code == 200
    finding = check.json()["findings"][0]
    assert (finding["rule_id"], finding["source"]) == ("sut-icd-required-insulin", "sut_service")


def test_check_endpoint_without_new_fields_still_works_and_local_findings_are_local(client):
    payload = {"prescription_id": "rx-1", "patient_id": "p-1", "prescribed_at": "2026-06-14",
               "items": [{"item_code": "A", "item_name": "X", "quantity": 0, "dosage": "1x1"}]}
    findings = client.post("/v1/prescriptions/check", json=payload).json()["findings"]
    assert [(f["rule_id"], f["source"]) for f in findings] == [("positive-quantity", "local")]


def test_api_rejects_negative_usage_days(client):
    payload = {"prescription_id": "rx-1", "patient_id": "p-1", "prescribed_at": "2026-06-14",
               "items": [{"item_code": "A", "item_name": "X", "quantity": 1, "usage_days": -1}]}
    assert client.post("/v1/prescriptions/check", json=payload).status_code == 422
