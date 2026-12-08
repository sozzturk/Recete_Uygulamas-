import json
import logging
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api.dependencies import get_upload_audit_use_case
from app.application.use_cases import BatchAuditSummary, BatchAuditUseCase, UploadAuditUseCase
from app.core.models import AuditFinding, AuditReport
from app.core.rule_engine import RuleEngine
from app.infrastructure.rule_providers import JsonFileRuleProvider
from app.main import app

TODAY = date(2026, 6, 15)
SAMPLE_RULES = Path(__file__).resolve().parents[1] / "data" / "sample_rules.json"
URL = "/v1/prescriptions/upload"

CSV_TEXT = (
    "prescription_id,patient_id,prescribed_at,item_code,item_name,quantity,dosage\n"
    "rx-ok,p-1,2026-06-01,A,Aspirin,2,1x1\n"
    "rx-err,p-2,2026-06-01,A,Aspirin,21,1x1\n"
    "rx-warn,p-3,2026-06-01,A,Aspirin,1,1x1\n"
    "rx-warn,p-3,2026-06-01,A,Aspirin,1,1x1\n"
)


def _json_text():
    def rx(rid, pid, items):
        return {"prescription_id": rid, "patient_id": pid, "prescribed_at": "2026-06-01", "items": items}

    item = lambda qty: {"item_code": "A", "item_name": "Aspirin", "quantity": qty}  # noqa: E731
    return json.dumps(
        [rx("rx-ok", "p-1", [item(2)]), rx("rx-err", "p-2", [item(21)]), rx("rx-warn", "p-3", [item(1), item(1)])]
    )


@pytest.fixture
def client():
    app.dependency_overrides[get_upload_audit_use_case] = lambda: UploadAuditUseCase(
        BatchAuditUseCase(JsonFileRuleProvider(SAMPLE_RULES), RuleEngine(today=lambda: TODAY))
    )
    yield TestClient(app)
    app.dependency_overrides.clear()


def _upload(client, name, content, mime="application/octet-stream"):
    return client.post(URL, files={"file": (name, content, mime)})


def _assert_summary(body):
    assert body["total_prescriptions"] == 3
    assert body["passed_prescriptions"] == 2  # warnings do not fail a prescription
    assert body["error_prescriptions"] == 1
    assert body["warning_prescriptions"] == 1
    by_id = {p["prescription_id"]: p for p in body["prescriptions"]}
    assert by_id["rx-ok"]["findings"] == []
    assert [f["rule_id"] for f in by_id["rx-err"]["findings"]] == ["max-item-quantity"]
    assert by_id["rx-err"]["passed"] is False
    assert [f["rule_id"] for f in by_id["rx-warn"]["findings"]] == ["duplicate-item"]
    assert by_id["rx-warn"]["passed"] is True


def test_upload_json_returns_summary(client):
    response = _upload(client, "batch.json", _json_text(), "application/json")
    assert response.status_code == 200
    _assert_summary(response.json())


def test_upload_csv_returns_summary(client):
    response = _upload(client, "batch.csv", CSV_TEXT, "text/csv")
    assert response.status_code == 200
    _assert_summary(response.json())


def test_upload_extension_is_case_insensitive_and_accepts_bom(client):
    response = _upload(client, "BATCH.CSV", b"\xef\xbb\xbf" + CSV_TEXT.encode("utf-8"))
    assert response.status_code == 200
    assert response.json()["total_prescriptions"] == 3


@pytest.mark.parametrize("name", ["batch.txt", "batch.xlsx", "batch", "batch.json.exe"])
def test_upload_rejects_unsupported_extension(client, name):
    response = _upload(client, name, _json_text())
    assert response.status_code == 400


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("bad.json", "{not json"),
        ("bad.json", "[]"),
        ("bad.json", '[{"prescription_id": "rx-1"}]'),
        ("bad.json", b"\xff\xfe\x00"),
        ("bad.csv", ""),
        ("bad.csv", "foo,bar\n1,2\n"),
        ("bad.csv", "prescription_id,patient_id,prescribed_at,item_code,item_name,quantity\nrx,p,2026-99-99,A,X,1\n"),
        ("bad.csv", b"\xff\xfe\x00"),
    ],
)
def test_upload_rejects_malformed_files_with_422(client, name, content):
    response = _upload(client, name, content)
    assert response.status_code == 422


def test_upload_requires_file(client):
    assert client.post(URL).status_code == 422


def test_upload_rejects_oversized_file(client, monkeypatch):
    monkeypatch.setattr("app.api.routes.MAX_UPLOAD_BYTES", 10)
    assert _upload(client, "big.json", _json_text()).status_code == 413


def test_error_responses_and_logs_do_not_leak_patient_data(client, caplog):
    secret = "rx-SECRET-123"
    csv_text = (
        "prescription_id,patient_id,prescribed_at,item_code,item_name,quantity\n"
        f"{secret},p-1,2026-06-01,A,X,1\n{secret},p-2,2026-06-01,A,X,1\n"  # inconsistent patient
    )
    with caplog.at_level(logging.DEBUG):
        response = _upload(client, "bad.csv", csv_text)
    assert response.status_code == 422
    assert secret not in response.text
    assert secret not in caplog.text


def test_summary_counts_prescription_with_error_and_warning_in_both():
    reports = [
        AuditReport("a", (AuditFinding("r1", "error", "m", "f"), AuditFinding("r2", "warning", "m", "f"))),
        AuditReport("b"),
    ]
    summary = BatchAuditSummary.from_reports(reports)
    assert (summary.total_prescriptions, summary.passed_prescriptions) == (2, 1)
    assert (summary.error_prescriptions, summary.warning_prescriptions) == (1, 1)
