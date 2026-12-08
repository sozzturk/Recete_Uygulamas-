"""End-to-end batch audit: JSON/CSV files -> readers -> BatchAuditUseCase -> API."""

import json
from dataclasses import asdict
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api.dependencies import get_batch_audit_use_case
from app.application.use_cases import BatchAuditUseCase
from app.core.rule_engine import RuleEngine
from app.infrastructure.readers import CsvPrescriptionReader, JsonPrescriptionReader
from app.infrastructure.rule_providers import JsonFileRuleProvider
from app.main import app

TODAY = date(2026, 6, 15)
SAMPLE_RULES = Path(__file__).resolve().parents[1] / "data" / "sample_rules.json"

CSV_HEADER = "prescription_id,patient_id,prescribed_at,item_code,item_name,quantity,dosage\n"
CSV_ROWS = (
    "rx-ok,p-1,2026-06-01,A,Aspirin,2,1x1\n"
    "rx-qty,p-2,2026-06-01,A,Aspirin,21,1x1\n"
    "rx-qty,p-2,2026-06-01,B,Parol,20,1x1\n"
    "rx-future,p-3,2026-06-16,A,Aspirin,1,1x1\n"
    "rx-dup,p-4,2026-06-01,A,Aspirin,1,1x1\n"
    "rx-dup,p-4,2026-06-01,A,Aspirin,1,1x1\n"
    "rx-nocode,p-5,2026-06-01,,Aspirin,0,1x1\n"
)

# prescription_id -> (passed, sorted rule ids)
EXPECTED = {
    "rx-ok": (True, []),
    "rx-qty": (False, ["max-item-quantity"]),
    "rx-future": (False, ["no-future-prescription-date"]),
    "rx-dup": (True, ["duplicate-item"]),  # duplicate is only a warning
    "rx-nocode": (False, ["positive-quantity", "required-item-code"]),
}


def _use_case() -> BatchAuditUseCase:
    return BatchAuditUseCase(
        JsonFileRuleProvider(SAMPLE_RULES), RuleEngine(today=lambda: TODAY)
    )


def _json_file(tmp_path, prescriptions):
    path = tmp_path / "batch.json"
    payload = [
        {**asdict(rx), "prescribed_at": rx.prescribed_at.isoformat(), "items": [asdict(i) for i in rx.items]}
        for rx in prescriptions
    ]
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


@pytest.fixture
def csv_prescriptions(tmp_path):
    path = tmp_path / "batch.csv"
    path.write_text(CSV_HEADER + CSV_ROWS, encoding="utf-8")
    return CsvPrescriptionReader().read(path)


def _summarize(reports):
    return {
        r.prescription_id: (r.passed, sorted(f.rule_id for f in r.findings)) for r in reports
    }


def _payload(prescription):
    return {
        "prescription_id": prescription.prescription_id,
        "patient_id": prescription.patient_id,
        "prescribed_at": prescription.prescribed_at.isoformat(),
        "items": [asdict(item) for item in prescription.items],
    }


def test_use_case_audits_csv_batch(csv_prescriptions):
    reports = _use_case().execute(csv_prescriptions)

    assert [r.prescription_id for r in reports] == list(EXPECTED)  # order preserved
    assert _summarize(reports) == EXPECTED


def test_json_and_csv_sources_give_identical_results(tmp_path, csv_prescriptions):
    json_prescriptions = JsonPrescriptionReader().read(_json_file(tmp_path, csv_prescriptions))

    assert _summarize(_use_case().execute(json_prescriptions)) == _summarize(
        _use_case().execute(csv_prescriptions)
    )


def test_use_case_with_empty_batch_returns_no_reports():
    assert _use_case().execute([]) == []


def test_batch_endpoint_audits_prescriptions_read_from_csv(csv_prescriptions):
    app.dependency_overrides[get_batch_audit_use_case] = _use_case
    try:
        response = TestClient(app).post(
            "/v1/prescriptions/batch-check",
            json={"prescriptions": [_payload(rx) for rx in csv_prescriptions]},
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    results = response.json()["results"]
    assert {
        r["prescription_id"]: (r["passed"], sorted(f["rule_id"] for f in r["findings"]))
        for r in results
    } == EXPECTED
    qty = next(r for r in results if r["prescription_id"] == "rx-qty")
    assert [f["item_code"] for f in qty["findings"]] == ["A"]  # only the 21-quantity item


def test_batch_endpoint_audits_prescriptions_read_from_json(tmp_path, csv_prescriptions):
    prescriptions = JsonPrescriptionReader().read(_json_file(tmp_path, csv_prescriptions))
    app.dependency_overrides[get_batch_audit_use_case] = _use_case
    try:
        response = TestClient(app).post(
            "/v1/prescriptions/batch-check",
            json={"prescriptions": [_payload(rx) for rx in prescriptions]},
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    assert [r["passed"] for r in response.json()["results"]] == [p for p, _ in EXPECTED.values()]


def test_batch_endpoint_rejects_empty_and_malformed_batches():
    client = TestClient(app)

    assert client.post("/v1/prescriptions/batch-check", json={"prescriptions": []}).status_code == 422
    bad = {"prescriptions": [{"prescription_id": "rx-1"}]}
    assert client.post("/v1/prescriptions/batch-check", json=bad).status_code == 422
