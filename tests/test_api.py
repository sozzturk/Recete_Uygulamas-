from fastapi.testclient import TestClient

from app.api.dependencies import get_audit_use_case, get_batch_audit_use_case
from app.core.models import AuditFinding, AuditReport
from app.main import app


class FakeAuditUseCase:
    def execute(self, prescription):
        return AuditReport(
            prescription_id=prescription.prescription_id,
            findings=(AuditFinding("test-rule", "error", "Kontrol başarısız", "quantity"),),
        )


class FakeBatchAuditUseCase:
    def execute(self, prescriptions):
        return [AuditReport(prescription.prescription_id) for prescription in prescriptions]


def _prescription_payload(prescription_id="rx-1"):
    return {
        "prescription_id": prescription_id,
        "patient_id": "patient-1",
        "prescribed_at": "2026-01-02",
        "items": [{"item_code": "drug-1", "item_name": "İlaç", "quantity": 1}],
    }


def test_health_endpoint():
    response = TestClient(app).get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_check_endpoint_returns_findings():
    app.dependency_overrides[get_audit_use_case] = FakeAuditUseCase
    try:
        response = TestClient(app).post(
            "/v1/prescriptions/check", json=_prescription_payload()
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    assert response.json()["passed"] is False
    assert response.json()["findings"][0]["rule_id"] == "test-rule"


def test_batch_check_endpoint_accepts_multiple_prescriptions():
    app.dependency_overrides[get_batch_audit_use_case] = FakeBatchAuditUseCase
    try:
        response = TestClient(app).post(
            "/v1/prescriptions/batch-check",
            json={"prescriptions": [_prescription_payload("rx-1"), _prescription_payload("rx-2")]},
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    assert [item["prescription_id"] for item in response.json()["results"]] == ["rx-1", "rx-2"]
