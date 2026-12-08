import json
import logging
import threading
import time
from datetime import date
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api import dependencies
from app.application.use_cases import (
    AuditPrescriptionUseCase,
    BatchAuditUseCase,
    UploadAuditUseCase,
)
from app.config import Settings
from app.core.errors import SutServiceError
from app.core.models import Prescription, PrescriptionItem, RuleDefinition
from app.core.rule_engine import RuleEngine
from app.infrastructure.rule_providers import JsonFileRuleProvider
from app.infrastructure.sut_providers import (
    CachingSutRuleProvider,
    HttpSutRuleProvider,
    MockSutRuleProvider,
    rule_from_sut_payload,
    rules_from_sut_response,
)
from app.main import app

TODAY = date(2026, 6, 15)
SAMPLE_RULES = Path(__file__).resolve().parents[1] / "data" / "sample_rules.json"

SUT_RULE = {
    "rule_id": "sut-dosage-required",
    "description": "d",
    "target": "item",
    "field": "dosage",
    "operator": "exists",
    "expected": True,
    "severity": "warning",
    "message": "SUT: doz gerekli",
}


# ---------------------------------------------------------------- helpers
class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        behavior = self.server.behavior
        if behavior.get("delay"):
            time.sleep(behavior["delay"])
        body = behavior.get("body", b"[]")
        self.send_response(behavior.get("status", 200))
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    def log_message(self, *args):  # keep test output quiet
        pass


@pytest.fixture
def sut_server():
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    server.behavior = {"body": json.dumps({"rules": [SUT_RULE]}).encode()}
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    server.url = f"http://127.0.0.1:{server.server_port}/rules"
    yield server
    server.shutdown()
    server.server_close()


def _rx(dosage=None, prescription_id="rx-1", quantity=1):
    return Prescription(
        prescription_id, "p-1", date(2026, 6, 1), (PrescriptionItem("A", "Aspirin", quantity, dosage),)
    )


def _payload(rx):
    return {
        "prescription_id": rx.prescription_id,
        "patient_id": rx.patient_id,
        "prescribed_at": rx.prescribed_at.isoformat(),
        "items": [
            {"item_code": i.item_code, "item_name": i.item_name, "quantity": i.quantity, "dosage": i.dosage}
            for i in rx.items
        ],
    }


def _local():
    return JsonFileRuleProvider(SAMPLE_RULES)


def _engine():
    return RuleEngine(today=lambda: TODAY)


class FailingSut:
    def get_sut_rules(self):
        raise SutServiceError("down")


# ---------------------------------------------------------------- conversion
def test_sut_payload_is_converted_to_core_rule_with_sut_source():
    rule = rule_from_sut_payload(SUT_RULE)
    assert isinstance(rule, RuleDefinition)
    assert (rule.rule_id, rule.operator, rule.source) == ("sut-dosage-required", "exists", "sut_service")


def test_response_accepts_list_and_wrapped_object():
    assert len(rules_from_sut_response([SUT_RULE])) == 1
    assert len(rules_from_sut_response({"rules": [SUT_RULE, SUT_RULE]})) == 2


@pytest.mark.parametrize(
    "payload",
    [
        "text",
        {"rules": "x"},
        [{"rule_id": "only-id"}],
        [{**SUT_RULE, "operator": "regex"}],
        [{**SUT_RULE, "target": "patient"}],
        [42],
    ],
)
def test_invalid_sut_responses_raise_service_error(payload):
    with pytest.raises(SutServiceError):
        rules_from_sut_response(payload)


def test_local_rules_default_to_local_source_and_findings_carry_source():
    report = _engine().evaluate(_rx(quantity=0), _local().get_rules())
    assert report.findings and {f.source for f in report.findings} == {"local"}
    sut_report = _engine().evaluate(_rx(), MockSutRuleProvider().get_sut_rules())
    assert [f.source for f in sut_report.findings] == ["sut_service"]


# ---------------------------------------------------------------- HTTP adapter
def test_http_provider_fetches_and_converts_rules(sut_server):
    rules = HttpSutRuleProvider(sut_server.url, 2).get_sut_rules()
    assert [r.rule_id for r in rules] == ["sut-dosage-required"]
    assert rules[0].source == "sut_service"


def test_http_provider_times_out(sut_server):
    sut_server.behavior["delay"] = 1.0
    with pytest.raises(SutServiceError, match="timed out"):
        HttpSutRuleProvider(sut_server.url, 0.2).get_sut_rules()


def test_http_provider_handles_server_error_and_malformed_body(sut_server):
    sut_server.behavior.update(status=500)
    with pytest.raises(SutServiceError):
        HttpSutRuleProvider(sut_server.url, 2).get_sut_rules()
    sut_server.behavior.update(status=200, body=b"{not json")
    with pytest.raises(SutServiceError):
        HttpSutRuleProvider(sut_server.url, 2).get_sut_rules()


def test_http_provider_handles_unreachable_service_without_leaking_details(caplog):
    provider = HttpSutRuleProvider("http://127.0.0.1:9/secret-path", 0.5)
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(SutServiceError) as info:
            provider.get_sut_rules()
    assert "secret-path" not in str(info.value)
    assert "secret-path" not in caplog.text


@pytest.mark.parametrize(("url", "timeout"), [("ftp://x", 1), ("", 1), ("http://x", 0)])
def test_http_provider_rejects_invalid_configuration(url, timeout):
    with pytest.raises(ValueError):
        HttpSutRuleProvider(url, timeout)


# ---------------------------------------------------------------- use cases
def test_single_batch_and_upload_flows_include_sut_rules():
    sut = MockSutRuleProvider()
    single = AuditPrescriptionUseCase(_local(), _engine(), sut).execute(_rx())
    assert [f.rule_id for f in single.findings] == ["sut-dosage-required"]

    batch = BatchAuditUseCase(_local(), _engine(), sut)
    reports = batch.execute([_rx(), _rx(dosage="1x1", prescription_id="rx-2")])
    assert [len(r.findings) for r in reports] == [1, 0]

    csv = (
        "prescription_id,patient_id,prescribed_at,item_code,item_name,quantity,dosage\n"
        "rx-1,p-1,2026-06-01,A,Aspirin,1,\n"
    ).encode()
    from app.infrastructure.readers import CsvPrescriptionReader

    summary = UploadAuditUseCase(batch).execute(csv, CsvPrescriptionReader())
    assert summary.warning_prescriptions == 1
    assert summary.prescriptions[0].findings[0].source == "sut_service"


def test_use_cases_without_sut_provider_are_unchanged():
    report = AuditPrescriptionUseCase(_local(), _engine()).execute(_rx())
    assert report.findings == ()


@pytest.mark.parametrize(
    "factory",
    [
        lambda: AuditPrescriptionUseCase(_local(), _engine(), FailingSut()).execute(_rx()),
        lambda: BatchAuditUseCase(_local(), _engine(), FailingSut()).execute([_rx()]),
    ],
)
def test_sut_failure_is_not_silently_ignored(factory):
    with pytest.raises(SutServiceError):
        factory()


# ---------------------------------------------------------------- API end to end
@pytest.fixture
def client():
    yield TestClient(app)
    app.dependency_overrides.clear()


def _override_with(sut):
    app.dependency_overrides[dependencies.get_audit_use_case] = lambda: AuditPrescriptionUseCase(
        _local(), _engine(), sut
    )
    batch = lambda: BatchAuditUseCase(_local(), _engine(), sut)  # noqa: E731
    app.dependency_overrides[dependencies.get_batch_audit_use_case] = batch
    app.dependency_overrides[dependencies.get_upload_audit_use_case] = lambda: UploadAuditUseCase(batch())


def test_api_endpoints_return_sut_findings_with_source(client, sut_server):
    _override_with(HttpSutRuleProvider(sut_server.url, 2))
    check = client.post("/v1/prescriptions/check", json=_payload(_rx()))
    assert check.status_code == 200
    assert check.json()["findings"][0]["source"] == "sut_service"

    batch = client.post("/v1/prescriptions/batch-check", json={"prescriptions": [_payload(_rx())]})
    assert batch.json()["results"][0]["findings"][0]["rule_id"] == "sut-dosage-required"

    upload = client.post(
        "/v1/prescriptions/upload",
        files={"file": ("rx.json", json.dumps([_payload(_rx())]), "application/json")},
    )
    assert upload.status_code == 200
    assert upload.json()["warning_prescriptions"] == 1
    assert upload.json()["passed_prescriptions"] == 1  # warning only


@pytest.mark.parametrize(
    ("method", "url", "kwargs"),
    [
        ("post", "/v1/prescriptions/check", {"json": _payload(_rx())}),
        ("post", "/v1/prescriptions/batch-check", {"json": {"prescriptions": [_payload(_rx())]}}),
        (
            "post",
            "/v1/prescriptions/upload",
            {"files": {"file": ("rx.json", json.dumps([_payload(_rx())]), "application/json")}},
        ),
    ],
)
def test_api_returns_503_without_leaking_data_when_sut_unavailable(client, caplog, method, url, kwargs):
    _override_with(FailingSut())
    with caplog.at_level(logging.DEBUG):
        response = getattr(client, method)(url, **kwargs)
    assert response.status_code == 503
    assert "rx-1" not in response.text and "p-1" not in response.text
    assert "rx-1" not in caplog.text


def test_api_returns_503_on_real_timeout(client, sut_server):
    sut_server.behavior["delay"] = 1.0
    _override_with(HttpSutRuleProvider(sut_server.url, 0.2))
    assert client.post("/v1/prescriptions/check", json=_payload(_rx())).status_code == 503


# ---------------------------------------------------------------- configuration wiring
def _settings(monkeypatch, **values):
    monkeypatch.setattr(dependencies, "get_settings", lambda: Settings(_env_file=None, **values))


def test_sut_disabled_by_default_adds_no_provider(monkeypatch):
    _settings(monkeypatch)
    assert dependencies._sut_provider() is None


def test_sut_enabled_selects_mock_or_http_provider(monkeypatch):
    _settings(monkeypatch, sut_service_enabled=True, sut_service_provider="mock")
    assert isinstance(dependencies._sut_provider(), MockSutRuleProvider)
    _settings(
        monkeypatch, sut_service_enabled=True, sut_service_url="http://localhost:1/r",
        sut_service_timeout=2, sut_service_cache_ttl=0,
    )
    assert isinstance(dependencies._sut_provider(), HttpSutRuleProvider)


def test_sut_enabled_with_invalid_configuration_fails_fast(monkeypatch):
    _settings(monkeypatch, sut_service_enabled=True)  # http provider but no URL
    with pytest.raises(ValueError):
        dependencies._sut_provider()
    _settings(monkeypatch, sut_service_enabled=True, sut_service_provider="other")
    with pytest.raises(ValueError):
        dependencies._sut_provider()


# ---------------------------------------------------------------- fail-open mode
def test_fail_open_continues_with_local_rules_and_flags_every_report():
    use_case = BatchAuditUseCase(_local(), _engine(), FailingSut(), sut_fail_open=True)
    reports = use_case.execute([_rx(quantity=0), _rx(prescription_id="rx-2")])

    ids = [[f.rule_id for f in r.findings] for r in reports]
    assert "positive-quantity" in ids[0] and ids[0][-1] == "sut-service-unavailable"
    assert ids[1] == ["sut-service-unavailable"]
    assert reports[1].passed  # warning only, but visibly degraded
    assert reports[1].findings[0].source == "sut_service"


def test_fail_open_single_flow_and_healthy_service_adds_no_flag():
    degraded = AuditPrescriptionUseCase(_local(), _engine(), FailingSut(), sut_fail_open=True)
    assert [f.rule_id for f in degraded.execute(_rx()).findings] == ["sut-service-unavailable"]
    healthy = AuditPrescriptionUseCase(_local(), _engine(), MockSutRuleProvider(), sut_fail_open=True)
    assert [f.rule_id for f in healthy.execute(_rx()).findings] == ["sut-dosage-required"]


def test_fail_open_api_upload_returns_200_with_flag(client):
    batch = lambda: BatchAuditUseCase(_local(), _engine(), FailingSut(), sut_fail_open=True)  # noqa: E731
    app.dependency_overrides[dependencies.get_upload_audit_use_case] = lambda: UploadAuditUseCase(batch())
    response = client.post(
        "/v1/prescriptions/upload",
        files={"file": ("rx.json", json.dumps([_payload(_rx())]), "application/json")},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["warning_prescriptions"] == 1
    assert body["prescriptions"][0]["findings"][0]["rule_id"] == "sut-service-unavailable"


def test_fail_open_setting_is_wired_from_configuration(monkeypatch):
    _settings(monkeypatch, sut_service_enabled=True, sut_service_provider="mock", sut_service_fail_open=True)
    assert dependencies.get_batch_audit_use_case()._sut_fail_open is True
    _settings(monkeypatch, sut_service_enabled=True, sut_service_provider="mock")
    assert dependencies.get_audit_use_case()._sut_fail_open is False


# ---------------------------------------------------------------- cache
class CountingSut:
    def __init__(self, fail=False):
        self.calls, self.fail = 0, fail

    def get_sut_rules(self):
        self.calls += 1
        if self.fail:
            raise SutServiceError("down")
        return MockSutRuleProvider().get_sut_rules()


def test_cache_serves_rules_until_ttl_expires():
    now = [0.0]
    inner = CountingSut()
    cache = CachingSutRuleProvider(inner, 60, clock=lambda: now[0])

    assert cache.get_sut_rules() == cache.get_sut_rules()
    assert inner.calls == 1
    now[0] = 59.9
    cache.get_sut_rules()
    assert inner.calls == 1
    now[0] = 60.0
    cache.get_sut_rules()
    assert inner.calls == 2


def test_cache_does_not_cache_failures_or_serve_stale_rules():
    now = [0.0]
    inner = CountingSut()
    cache = CachingSutRuleProvider(inner, 10, clock=lambda: now[0])
    cache.get_sut_rules()

    now[0] = 11.0
    inner.fail = True
    with pytest.raises(SutServiceError):  # expired entry is not served during an outage
        cache.get_sut_rules()
    with pytest.raises(SutServiceError):  # failure itself is retried, not cached
        cache.get_sut_rules()
    assert inner.calls == 3

    inner.fail = False
    assert cache.get_sut_rules()  # recovers immediately


def test_cache_returns_copies_and_rejects_non_positive_ttl():
    cache = CachingSutRuleProvider(CountingSut(), 60)
    cache.get_sut_rules().clear()
    assert len(cache.get_sut_rules()) == len(MockSutRuleProvider().get_sut_rules())
    with pytest.raises(ValueError):
        CachingSutRuleProvider(CountingSut(), 0)


def test_cache_reduces_http_calls_across_audits(sut_server):
    hits = []
    original = _Handler.do_GET
    _Handler.do_GET = lambda self: (hits.append(1), original(self))[1]
    try:
        provider = CachingSutRuleProvider(HttpSutRuleProvider(sut_server.url, 2), 60)
        use_case = AuditPrescriptionUseCase(_local(), _engine(), provider)
        for _ in range(3):
            assert use_case.execute(_rx()).findings[0].rule_id == "sut-dosage-required"
    finally:
        _Handler.do_GET = original
    assert len(hits) == 1


def test_wiring_shares_one_cached_provider_across_requests(monkeypatch):
    dependencies._http_sut_provider.cache_clear()
    _settings(monkeypatch, sut_service_enabled=True, sut_service_url="http://localhost:1/r", sut_service_cache_ttl=30)
    first, second = dependencies._sut_provider(), dependencies._sut_provider()
    assert isinstance(first, CachingSutRuleProvider) and first is second
    dependencies._http_sut_provider.cache_clear()
