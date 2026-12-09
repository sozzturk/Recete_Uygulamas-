"""Audit history: repository (in-memory SQLite), use cases, API endpoints, privacy."""

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect

from app.api import dependencies
from app.application.use_cases import (
    AuditHistoryUseCase,
    AuditNotFoundError,
    AuditPrescriptionUseCase,
    BatchAuditUseCase,
    UploadAuditUseCase,
)
from app.config import Settings
from app.core.errors import AuditStorageError
from app.core.models import AuditFinding, AuditReport, Prescription, PrescriptionItem
from app.core.rule_engine import RuleEngine
from app.infrastructure.audit_repository import SqlAlchemyAuditRepository
from app.infrastructure.database import Base, create_db_engine
from app.infrastructure.export_reader import ExportPrescriptionReader
from app.infrastructure.readers import CsvPrescriptionReader, JsonPrescriptionReader
from app.infrastructure.rule_providers import JsonFileRuleProvider
from app.infrastructure.sut_providers import MockSutRuleProvider
from app.main import app

ROOT = Path(__file__).resolve().parents[1]
ORIGINAL_GET_REPOSITORY = dependencies._get_repository  # captured before the autouse fixture patches it
RULES = JsonFileRuleProvider(ROOT / "data" / "sample_rules.json")
FIXED_TODAY = datetime(2026, 6, 15).date()

# Values that must never end up in the database or in API history responses.
SECRET_PATIENT = "TC-12345678901"
SECRET_NAME = "Ahmet Yilmaz Ozel Ilac"
SECRET_FILE = "ahmet_yilmaz_receteleri"


@pytest.fixture
def engine():
    engine = create_db_engine("sqlite://")
    yield engine
    engine.dispose()


@pytest.fixture
def repo(engine):
    return SqlAlchemyAuditRepository(engine)


def finding(rule="r1", severity="error", source="local", item_code="A", message="Mesaj", field="quantity"):
    return AuditFinding(rule, severity, message, field, item_code, source)


def reports():
    return [
        AuditReport("rx-1", (finding(), finding("r2", "warning", "sut_service", None, "Türkçe mesaj ğüşıöç", "dosage"))),
        AuditReport("rx-2"),
        AuditReport("rx-3", (finding("r3", "warning"),)),
    ]


def rx(rid="rx-1", patient=SECRET_PATIENT, quantity=1, name=SECRET_NAME, code="A", dosage="1x1"):
    return Prescription(rid, patient, datetime(2026, 6, 1).date(), (PrescriptionItem(code, name, quantity, dosage),))


def batch_use_case(repository):
    return BatchAuditUseCase(RULES, RuleEngine(today=lambda: FIXED_TODAY), MockSutRuleProvider(), repository=repository)


# ----------------------------------------------------------------- repository
def test_save_returns_summary_with_counts_and_metadata(repo):
    summary = repo.save("batch", None, reports())
    assert re.fullmatch(r"[0-9a-f]{32}", summary.audit_id)
    assert (summary.source, summary.file_format) == ("batch", None)
    assert (summary.counts.total_prescriptions, summary.counts.passed_prescriptions) == (3, 2)
    assert (summary.counts.error_prescriptions, summary.counts.warning_prescriptions) == (1, 2)
    assert summary.created_at.tzinfo is not None
    assert abs(datetime.now(timezone.utc) - summary.created_at) < timedelta(seconds=30)


def test_get_session_round_trips_reports_and_findings_in_order(repo):
    original = reports()
    audit_id = repo.save("upload", "export", original).audit_id
    detail = repo.get_session(audit_id)
    assert detail.reports == tuple(original)
    assert (detail.summary.source, detail.summary.file_format) == ("upload", "export")
    assert detail.summary.audit_id == audit_id


def test_order_of_many_prescriptions_and_findings_is_preserved(repo):
    many = [AuditReport(f"rx-{i}", tuple(finding(f"r{j}") for j in range(3))) for i in range(25)]
    detail = repo.get_session(repo.save("batch", None, many).audit_id)
    assert [r.prescription_id for r in detail.reports] == [f"rx-{i}" for i in range(25)]
    assert [f.rule_id for f in detail.reports[0].findings] == ["r0", "r1", "r2"]


def test_list_sessions_is_newest_first_with_pagination(repo):
    ids = [repo.save("single", None, [AuditReport(f"rx-{i}")]).audit_id for i in range(5)]
    listed = repo.list_sessions()
    assert [s.audit_id for s in listed] == ids[::-1]
    assert [s.audit_id for s in repo.list_sessions(limit=2, offset=1)] == [ids[3], ids[2]]
    assert repo.list_sessions(limit=10, offset=10) == []


def test_empty_store_and_unknown_ids(repo):
    assert repo.list_sessions() == []
    assert repo.get_session("0" * 32) is None
    assert repo.get_session("'; DROP TABLE audit_sessions; --") is None
    repo.save("single", None, [AuditReport("rx-1")])
    assert len(repo.list_sessions()) == 1  # table still there


def test_session_without_reports_and_unsupported_source(repo):
    empty = repo.save("batch", None, [])
    assert empty.counts.total_prescriptions == 0 and repo.get_session(empty.audit_id).reports == ()
    with pytest.raises(ValueError):
        repo.save("manual", None, [])


def test_overlong_identifiers_are_clipped_instead_of_failing(repo):
    long_report = AuditReport("x" * 400, (finding(rule="r" * 300, item_code="c" * 400),))
    detail = repo.get_session(repo.save("single", None, [long_report]).audit_id)
    assert len(detail.reports[0].prescription_id) == 255
    assert len(detail.reports[0].findings[0].rule_id) == 128


def test_storage_failures_are_wrapped_without_leaking_details(engine, repo, caplog):
    Base.metadata.drop_all(engine)
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(AuditStorageError) as info:
            repo.save("single", None, [AuditReport("rx-SECRET-9", (finding(),))])
        with pytest.raises(AuditStorageError):
            repo.list_sessions()
        with pytest.raises(AuditStorageError):
            repo.get_session("a" * 32)
    for text in (str(info.value), caplog.text):
        assert "INSERT" not in text and "rx-SECRET-9" not in text and "audit_sessions" not in text


def test_file_database_creates_directories_and_persists_between_connections(tmp_path):
    url = f"sqlite:///{(tmp_path / 'nested' / 'dir' / 'audit.db').as_posix()}"
    first = create_db_engine(url)
    audit_id = SqlAlchemyAuditRepository(first).save("batch", None, reports()).audit_id
    first.dispose()
    second = create_db_engine(url)
    try:
        assert SqlAlchemyAuditRepository(second).get_session(audit_id).summary.counts.total_prescriptions == 3
    finally:
        second.dispose()
    assert (tmp_path / "nested" / "dir" / "audit.db").exists()


def test_invalid_database_url_is_rejected_without_echoing_it():
    with pytest.raises(ValueError) as info:
        create_db_engine("not a url with secret-password")
    assert "secret-password" not in str(info.value)


# ----------------------------------------------------------------- privacy
ALLOWED_COLUMNS = {
    "audit_sessions": {"id", "audit_id", "created_at", "source", "file_format", "total_prescriptions",
                       "passed_prescriptions", "error_prescriptions", "warning_prescriptions"},
    "audit_prescription_results": {"id", "audit_session_id", "position", "prescription_id", "passed"},
    "audit_findings": {"id", "prescription_result_id", "position", "rule_id", "severity", "source",
                       "message", "field", "item_code"},
    # rule definitions: no per-patient or per-prescription data at all
    "rules": {"id", "rule_id", "position", "description", "target", "field", "operator", "expected",
              "severity", "message", "item_codes", "enabled"},
}


def test_schema_has_no_personal_data_columns(engine, repo):
    """Allow-list: adding any column (e.g. patient name/phone/TC) fails this test until reviewed."""
    inspector = inspect(engine)
    assert set(inspector.get_table_names()) == set(ALLOWED_COLUMNS)
    for table, allowed in ALLOWED_COLUMNS.items():
        assert {c["name"] for c in inspector.get_columns(table)} == allowed


def test_core_history_models_have_no_personal_fields():
    from dataclasses import fields

    from app.core.models import AuditCounts, AuditSessionDetail, AuditSessionSummary

    forbidden = {"patient_id", "patient", "name", "phone", "tc", "national_id", "file_name", "filename", "item_name"}
    for model in (AuditCounts, AuditSessionSummary, AuditSessionDetail, AuditReport, AuditFinding):
        assert not forbidden & {f.name for f in fields(model)}


def _database_dump(engine) -> str:
    connection = engine.raw_connection()
    try:
        return "\n".join(connection.driver_connection.iterdump())
    finally:
        connection.close()


def test_no_patient_data_reaches_the_database_via_any_flow(engine, repo):
    patient_rx = rx(quantity=99)  # produces findings, with patient id and a person-like drug name
    AuditPrescriptionUseCase(RULES, RuleEngine(today=lambda: FIXED_TODAY), repository=repo).execute(patient_rx)
    batch_use_case(repo).execute([patient_rx])
    content = json.dumps([{
        "prescription_id": "rx-9", "patient_id": SECRET_PATIENT, "prescribed_at": "2026-06-01",
        "items": [{"item_code": "A", "item_name": SECRET_NAME, "quantity": 99}],
    }]).encode()
    UploadAuditUseCase(batch_use_case(repo)).execute(content, JsonPrescriptionReader(), "standard")

    dump = _database_dump(engine)
    assert "rx-1" in dump and "max-item-quantity" in dump  # data really was stored
    for secret in (SECRET_PATIENT, SECRET_NAME, SECRET_FILE, "12345678901"):
        assert secret not in dump


# ----------------------------------------------------------------- use cases
def test_single_flow_records_a_session(repo):
    use_case = AuditPrescriptionUseCase(RULES, RuleEngine(today=lambda: FIXED_TODAY), repository=repo)
    report = use_case.execute(rx(quantity=0))
    detail = repo.get_session(use_case.last_audit_id)
    assert detail.summary.source == "single" and detail.reports == (report,)


def test_batch_flow_records_one_session_in_input_order(repo):
    use_case = batch_use_case(repo)
    returned = use_case.execute([rx("rx-b"), rx("rx-a", quantity=0)])
    detail = repo.get_session(use_case.last_audit_id)
    assert detail.summary.source == "batch" and detail.reports == tuple(returned)
    assert [r.prescription_id for r in detail.reports] == ["rx-b", "rx-a"]
    assert len(repo.list_sessions()) == 1


def test_batch_flow_stores_sut_service_findings_with_their_source(repo):
    use_case = batch_use_case(repo)
    use_case.execute([rx(dosage=None)])  # missing dosage -> SUT warning
    sources = {f.source for r in repo.get_session(use_case.last_audit_id).reports for f in r.findings}
    assert sources == {"sut_service"}


@pytest.mark.parametrize(
    ("reader", "name", "content", "fmt"),
    [
        (JsonPrescriptionReader(), "j", json.dumps([{"prescription_id": "r1", "patient_id": "p", "prescribed_at": "2026-06-01",
                                                     "items": [{"item_code": "A", "item_name": "X", "quantity": 1, "dosage": "1x1"}]}]), "standard"),
        (CsvPrescriptionReader(), "c", "prescription_id,patient_id,prescribed_at,item_code,item_name,quantity,dosage\nr1,p,2026-06-01,A,X,1,1x1\n", "standard"),
        (ExportPrescriptionReader(), "e", "Recete No;Hasta No;Tarih;Ilac Kodu;Ilac Adi;Adet;Doz\nr1;p;01.06.2026;A;X;1;1x1\n", "export"),
    ],
)
def test_upload_flow_records_session_with_format_for_every_reader(repo, reader, name, content, fmt):
    summary = UploadAuditUseCase(batch_use_case(repo)).execute(content.encode(), reader, fmt)
    assert summary.audit_id is not None
    stored = repo.get_session(summary.audit_id).summary
    assert (stored.source, stored.file_format) == ("upload", fmt)
    assert stored.counts.total_prescriptions == summary.total_prescriptions == 1


class BrokenRepository:
    def save(self, *args, **kwargs):
        raise AuditStorageError("down")


def test_storage_failure_never_fails_the_audit_and_logs_no_data(caplog):
    with caplog.at_level(logging.DEBUG):
        single = AuditPrescriptionUseCase(RULES, RuleEngine(today=lambda: FIXED_TODAY), repository=BrokenRepository())
        batch = batch_use_case(BrokenRepository())
        assert single.execute(rx("rx-SECRET-1", quantity=0)).findings
        assert batch.execute([rx("rx-SECRET-1")])
        summary = UploadAuditUseCase(batch).execute(
            json.dumps([{"prescription_id": "rx-SECRET-1", "patient_id": SECRET_PATIENT, "prescribed_at": "2026-06-01",
                         "items": [{"item_code": "A", "item_name": "X", "quantity": 1}]}]).encode(),
            JsonPrescriptionReader(),
        )
    assert single.last_audit_id is None and batch.last_audit_id is None and summary.audit_id is None
    assert "could not be saved" in caplog.text
    assert "rx-SECRET-1" not in caplog.text and SECRET_PATIENT not in caplog.text


def test_unexpected_repository_errors_are_not_swallowed():
    class Buggy:
        def save(self, *args, **kwargs):
            raise RuntimeError("bug")

    with pytest.raises(RuntimeError):
        batch_use_case(Buggy()).execute([rx()])


def test_flows_without_repository_and_empty_batches_record_nothing(repo):
    use_case = batch_use_case(None)
    assert use_case.execute([rx()]) and use_case.last_audit_id is None
    empty = batch_use_case(repo)
    assert empty.execute([]) == [] and empty.last_audit_id is None
    assert repo.list_sessions() == []


def test_history_use_case_clamps_limit_and_raises_for_unknown_audit(repo):
    seen = {}

    class Spy:
        def list_sessions(self, limit, offset):
            seen.update(limit=limit, offset=offset)
            return []

        def get_session(self, audit_id):
            return None

    use_case = AuditHistoryUseCase(Spy())
    use_case.list_sessions(limit=10_000, offset=-5)
    assert seen == {"limit": AuditHistoryUseCase.MAX_LIMIT, "offset": 0}
    use_case.list_sessions(limit=0)
    assert seen["limit"] == 1
    with pytest.raises(AuditNotFoundError):
        use_case.get_session("missing")


# ----------------------------------------------------------------- API
@pytest.fixture
def client(repo):
    """Real use cases wired to the in-memory repository."""
    def batch():
        return batch_use_case(repo)

    app.dependency_overrides[dependencies.get_audit_use_case] = lambda: AuditPrescriptionUseCase(
        RULES, RuleEngine(today=lambda: FIXED_TODAY), MockSutRuleProvider(), repository=repo
    )
    app.dependency_overrides[dependencies.get_batch_audit_use_case] = batch
    app.dependency_overrides[dependencies.get_upload_audit_use_case] = lambda: UploadAuditUseCase(batch())
    app.dependency_overrides[dependencies.get_audit_history_use_case] = lambda: AuditHistoryUseCase(repo)
    yield TestClient(app)
    app.dependency_overrides.clear()


def payload(rid="rx-1", quantity=1, patient=SECRET_PATIENT):
    return {
        "prescription_id": rid, "patient_id": patient, "prescribed_at": "2026-06-01",
        "items": [{"item_code": "A", "item_name": SECRET_NAME, "quantity": quantity, "dosage": "1x1"}],
    }


def upload(client, records, name=f"{SECRET_FILE}.json", fmt=None):
    url = "/v1/prescriptions/upload" + (f"?format={fmt}" if fmt else "")
    return client.post(url, files={"file": (name, json.dumps(records), "application/json")})


def test_end_to_end_upload_is_listed_and_retrievable(client):
    response = upload(client, [payload("rx-ok"), payload("rx-bad", quantity=99)])
    body = response.json()
    assert response.status_code == 200 and re.fullmatch(r"[0-9a-f]{32}", body["audit_id"])

    listing = client.get("/v1/audits").json()
    assert (listing["limit"], listing["offset"]) == (50, 0)
    (entry,) = listing["audits"]
    assert entry["audit_id"] == body["audit_id"]
    assert (entry["source"], entry["file_format"]) == ("upload", "standard")
    assert (entry["total_prescriptions"], entry["passed_prescriptions"]) == (2, 1)
    assert (entry["error_prescriptions"], entry["warning_prescriptions"]) == (1, 0)
    assert datetime.fromisoformat(entry["created_at"]).tzinfo is not None

    detail = client.get(f"/v1/audits/{body['audit_id']}").json()
    assert detail["prescriptions"] == body["prescriptions"]  # identical to the upload response
    bad = next(p for p in detail["prescriptions"] if p["prescription_id"] == "rx-bad")
    assert [(f["rule_id"], f["source"], f["item_code"]) for f in bad["findings"]] == [("max-item-quantity", "local", "A")]
    assert {k: detail[k] for k in ("total_prescriptions", "source")} == {"total_prescriptions": 2, "source": "upload"}


def test_all_three_flows_are_recorded_newest_first(client):
    single = client.post("/v1/prescriptions/check", json=payload("rx-s"))
    batch = client.post("/v1/prescriptions/batch-check", json={"prescriptions": [payload("rx-b1"), payload("rx-b2")]})
    uploaded = upload(client, [payload("rx-u")], fmt="standard")
    assert single.headers["x-audit-id"] and batch.json()["audit_id"] and uploaded.json()["audit_id"]

    audits = client.get("/v1/audits").json()["audits"]
    assert [a["source"] for a in audits] == ["upload", "batch", "single"]
    assert [a["audit_id"] for a in audits] == [uploaded.json()["audit_id"], batch.json()["audit_id"], single.headers["x-audit-id"]]
    assert [a["total_prescriptions"] for a in audits] == [1, 2, 1]
    # existing response bodies are unchanged apart from the additive audit_id
    assert set(single.json()) == {"prescription_id", "passed", "findings"}


def test_export_format_upload_is_stored_with_its_format(client):
    text = "Recete No;Tarih;Ilac Kodu;Adet;Doz\nr1;01.06.2026;A;1;1x1\n"
    response = client.post("/v1/prescriptions/upload?format=export", files={"file": ("e.csv", text)})
    assert client.get("/v1/audits").json()["audits"][0]["file_format"] == "export"
    assert response.json()["audit_id"]


def test_pagination_and_parameter_validation(client):
    for i in range(5):
        client.post("/v1/prescriptions/check", json=payload(f"rx-{i}"))
    page = client.get("/v1/audits?limit=2&offset=1").json()
    assert (page["limit"], page["offset"], len(page["audits"])) == (2, 1, 2)
    assert client.get("/v1/audits?limit=0").status_code == 422
    assert client.get("/v1/audits?limit=201").status_code == 422
    assert client.get("/v1/audits?offset=-1").status_code == 422
    assert client.get("/v1/audits?offset=100").json()["audits"] == []


def test_unknown_audit_returns_404(client):
    assert client.get("/v1/audits/" + "0" * 32).status_code == 404
    assert client.get("/v1/audits/not-an-id").status_code == 404
    assert client.get("/v1/audits/%27%3B%20DROP%20TABLE%20audit_sessions").status_code == 404


def test_history_responses_and_database_contain_no_patient_data(client, engine):
    upload(client, [payload("rx-1", quantity=99)])
    client.post("/v1/prescriptions/check", json=payload("rx-2", quantity=99))
    audits = client.get("/v1/audits")
    detail = client.get(f"/v1/audits/{audits.json()['audits'][-1]['audit_id']}")
    for text in (audits.text, detail.text, _database_dump(engine)):
        for secret in (SECRET_PATIENT, SECRET_NAME, SECRET_FILE):
            assert secret not in text


def test_history_endpoints_return_503_when_history_is_disabled_but_audits_still_work():
    client = TestClient(app)  # autouse fixture: no repository configured
    assert client.get("/v1/audits").status_code == 503
    assert client.get("/v1/audits/" + "0" * 32).json() == {"detail": "Audit history is unavailable"}
    app.dependency_overrides[dependencies.get_upload_audit_use_case] = lambda: UploadAuditUseCase(batch_use_case(None))
    try:
        response = upload(client, [payload()])
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 200 and response.json()["audit_id"] is None


def test_history_endpoint_returns_503_when_the_store_fails(engine, repo):
    app.dependency_overrides[dependencies.get_audit_history_use_case] = lambda: AuditHistoryUseCase(repo)
    Base.metadata.drop_all(engine)
    try:
        response = TestClient(app).get("/v1/audits")
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 503 and "audit_sessions" not in response.text


def test_failed_saving_still_returns_the_audit_over_the_api(engine, repo):
    app.dependency_overrides[dependencies.get_audit_use_case] = lambda: AuditPrescriptionUseCase(
        RULES, RuleEngine(today=lambda: FIXED_TODAY), repository=repo
    )
    Base.metadata.drop_all(engine)
    try:
        response = TestClient(app).post("/v1/prescriptions/check", json=payload(quantity=0))
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 200 and "x-audit-id" not in response.headers
    assert response.json()["findings"]


# ----------------------------------------------------------------- configuration wiring
def _settings(monkeypatch, **values):
    base = {"_env_file": None, "rules_file": str(ROOT / "data" / "sample_rules.json")}
    monkeypatch.setattr(dependencies, "get_settings", lambda: Settings(**{**base, **values}))
    monkeypatch.setattr(dependencies, "_get_repository", ORIGINAL_GET_REPOSITORY)


def test_default_database_url_is_a_local_sqlite_file():
    assert Settings(_env_file=None, database_url=Settings.model_fields["database_url"].default).database_url == "sqlite:///./data/audit.db"
    assert "DATABASE_URL=sqlite:///./data/audit.db" in (ROOT / ".env.example").read_text(encoding="utf-8")


def test_wiring_shares_one_repository_per_url_and_injects_it(monkeypatch):
    _settings(monkeypatch, database_url="sqlite://")
    repository = dependencies._get_repository()
    assert repository is dependencies._get_repository()
    for use_case in (dependencies.get_audit_use_case(), dependencies.get_batch_audit_use_case()):
        assert use_case._repository is repository
    assert dependencies.get_audit_history_use_case()._repository is repository


def test_empty_database_url_disables_history(monkeypatch):
    _settings(monkeypatch, database_url="  ")
    assert dependencies._get_repository() is None
    assert dependencies.get_batch_audit_use_case()._repository is None
    with pytest.raises(AuditStorageError):
        dependencies.get_audit_history_use_case()


def test_invalid_database_url_fails_fast(monkeypatch):
    _settings(monkeypatch, database_url="definitely not a url")
    with pytest.raises(ValueError):
        dependencies._get_repository()


def test_unavailable_database_is_retried_on_the_next_request(monkeypatch):
    _settings(monkeypatch, database_url="sqlite://")
    real = dependencies.SqlAlchemyAuditRepository
    calls = []

    def flaky(engine):
        calls.append(1)
        if len(calls) == 1:
            raise AuditStorageError("down")
        return real(engine)

    monkeypatch.setattr(dependencies, "SqlAlchemyAuditRepository", flaky)
    assert dependencies._get_repository() is None  # first try fails, audits keep working
    assert dependencies._get_repository() is not None  # failure was not cached
    assert len(calls) == 2


# ----------------------------------------------------------------- repository/ignore hygiene
def test_gitignore_excludes_local_databases_secrets_and_keeps_env_example():
    lines = {line.strip() for line in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()}
    assert {"*.db", "*.sqlite3", ".env", "!.env.example"} <= lines
