"""Rule definitions in the database: repository, seeding, provider wiring and end-to-end audits."""

import json
import logging
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect

from app.api import dependencies
from app.application.use_cases import (
    AuditPrescriptionUseCase,
    BatchAuditUseCase,
    SeedDefaultRulesUseCase,
)
from app.config import Settings
from app.core.errors import RuleStorageError, StorageError
from app.core.models import Prescription, PrescriptionItem, RuleDefinition
from app.core.rule_engine import RuleEngine
from app.infrastructure.database import Base, create_db_engine
from app.infrastructure.rule_providers import JsonFileRuleProvider, MockRuleProvider
from app.infrastructure.rule_repository import SqlAlchemyRuleRepository
from app.main import app

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_RULES = ROOT / "data" / "sample_rules.json"
ORIGINAL_GET_RULE_REPOSITORY = dependencies._get_rule_repository
ORIGINAL_GET_REPOSITORY = dependencies._get_repository
TODAY = date(2026, 6, 15)


@pytest.fixture
def engine():
    engine = create_db_engine("sqlite://")
    yield engine
    engine.dispose()


@pytest.fixture
def repo(engine):
    return SqlAlchemyRuleRepository(engine)


@pytest.fixture
def defaults():
    return JsonFileRuleProvider(SAMPLE_RULES).get_rules()


@pytest.fixture
def seeded(repo, defaults):
    repo.seed_missing(defaults)
    return repo


def make_rule(rule_id="r1", **overrides):
    base = dict(rule_id=rule_id, description="d", target="item", field="quantity", operator="gt",
                expected=0, severity="error", message="m")
    return RuleDefinition(**{**base, **overrides})


def rx(quantity=1, code="A", dosage="1x1", day=date(2026, 6, 1)):
    return Prescription("rx-1", "p-1", day, (PrescriptionItem(code, "Ilac", quantity, dosage),))


def rule_ids(report):
    return sorted(f.rule_id for f in report.findings)


# ------------------------------------------------------------------ seeding
def test_seeding_an_empty_store_copies_the_json_rules_exactly(repo, defaults):
    assert repo.seed_missing(defaults) == len(defaults) == 9
    assert repo.get_rules() == defaults  # same fields, same evaluation order
    assert all(rule.source == "local" and rule.enabled for rule in repo.get_rules())


def test_seeding_is_idempotent_and_never_overwrites_edits_or_disabled_rules(seeded, defaults):
    seeded.upsert_rule(make_rule("max-item-quantity", operator="lte", expected=5, message="edited"))
    seeded.set_enabled("positive-quantity", False)
    assert seeded.seed_missing(defaults) == 0
    assert seeded.get_rule("max-item-quantity").expected == 5
    assert seeded.get_rule("max-item-quantity").message == "edited"
    assert seeded.get_rule("positive-quantity").enabled is False
    assert len(seeded.list_rules()) == 9


def test_seeding_adds_only_new_rules_after_the_defaults_grow(seeded, defaults):
    extra = make_rule("brand-new")
    assert seeded.seed_missing([*defaults, extra]) == 1
    assert seeded.list_rules()[-1].rule_id == "brand-new"  # appended after existing rules


def test_deleted_default_rules_come_back_on_reseed_but_disabled_ones_do_not(seeded, defaults):
    seeded.delete_rule("duplicate-item")
    seeded.set_enabled("positive-quantity", False)
    assert seeded.seed_missing(defaults) == 1
    assert seeded.get_rule("duplicate-item") is not None
    assert seeded.get_rule("positive-quantity").enabled is False


def test_two_processes_seeding_the_same_database_do_not_duplicate(engine, defaults):
    first, second = SqlAlchemyRuleRepository(engine), SqlAlchemyRuleRepository(engine)
    assert first.seed_missing(defaults) == 9
    assert second.seed_missing(defaults) == 0
    assert len(first.list_rules()) == 9


def test_seeding_validates_everything_before_writing(repo):
    with pytest.raises(ValueError):
        repo.seed_missing([make_rule("ok"), make_rule("bad", operator="regex")])
    assert repo.list_rules() == []  # nothing was inserted
    with pytest.raises(ValueError, match="Duplicate"):
        repo.seed_missing([make_rule("same"), make_rule("same")])


def test_seed_use_case_reads_defaults_from_any_rule_provider(repo):
    assert SeedDefaultRulesUseCase(MockRuleProvider(), repo).execute() == 1
    assert SeedDefaultRulesUseCase(MockRuleProvider(), repo).execute() == 0
    assert [r.rule_id for r in repo.get_rules()] == ["positive-quantity"]


# ------------------------------------------------------------------ reading and managing
def test_get_rules_returns_only_enabled_rules_in_order_and_list_rules_returns_all(seeded):
    seeded.set_enabled("required-patient-id", False)
    enabled_ids = [r.rule_id for r in seeded.get_rules()]
    all_ids = [r.rule_id for r in seeded.list_rules()]
    assert "required-patient-id" not in enabled_ids and "required-patient-id" in all_ids
    assert [i for i in all_ids if i != "required-patient-id"] == enabled_ids
    assert [r for r in seeded.list_rules() if not r.enabled][0].rule_id == "required-patient-id"


def test_upsert_inserts_updates_in_place_and_keeps_order(seeded):
    before = [r.rule_id for r in seeded.list_rules()]
    seeded.upsert_rule(make_rule("positive-quantity", expected=1, message="updated"))
    seeded.upsert_rule(make_rule("appended"))
    after = [r.rule_id for r in seeded.list_rules()]
    assert after == [*before, "appended"]
    assert seeded.get_rule("positive-quantity").expected == 1


@pytest.mark.parametrize("expected", [0, 1.5, True, False, None, "text", ["E10", "E11"], {"k": 1}, "Türkçe ğüşıöç"])
def test_expected_values_round_trip_as_json(repo, expected):
    repo.upsert_rule(make_rule("r", expected=expected, operator="eq"))
    assert repo.get_rule("r").expected == expected


def test_scope_and_flags_round_trip(repo):
    repo.upsert_rule(make_rule("scoped", item_codes=("A", "B"), enabled=False, severity="warning"))
    stored = repo.get_rule("scoped")
    assert (stored.item_codes, stored.enabled, stored.severity) == (("A", "B"), False, "warning")
    repo.upsert_rule(make_rule("unscoped"))
    assert repo.get_rule("unscoped").item_codes is None


def test_set_enabled_and_delete_report_unknown_rules(repo):
    assert repo.set_enabled("missing", False) is False
    assert repo.delete_rule("missing") is False
    assert repo.get_rule("missing") is None
    repo.upsert_rule(make_rule("r"))
    assert repo.delete_rule("r") is True and repo.get_rule("r") is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"operator": "regex"},
        {"target": "patient"},
        {"severity": "critical"},
        {"rule_id": ""},
        {"rule_id": "   "},
        {"rule_id": "x" * 129},
        {"source": "sut_service"},
        {"operator": "max_age_days", "field": "prescribed_at", "target": "prescription", "expected": -1},
        {"item_codes": ("",)},
    ],
)
def test_invalid_rules_are_rejected(repo, overrides):
    with pytest.raises(ValueError):
        repo.upsert_rule(make_rule(**overrides))
    assert repo.list_rules() == []


def test_storage_failures_become_rule_storage_errors_without_details(engine, repo, caplog):
    Base.metadata.drop_all(engine)
    with caplog.at_level(logging.DEBUG):
        for call in (repo.get_rules, repo.list_rules, lambda: repo.get_rule("x"),
                     lambda: repo.upsert_rule(make_rule("secret-rule-name")),
                     lambda: repo.set_enabled("x", True), lambda: repo.delete_rule("x"),
                     lambda: repo.seed_missing([make_rule("secret-rule-name")])):
            with pytest.raises(RuleStorageError) as info:
                call()
            assert isinstance(info.value, StorageError)
            assert "INSERT" not in str(info.value) and "SELECT" not in str(info.value)
    assert "secret-rule-name" not in caplog.text and "SELECT" not in caplog.text


def test_rules_persist_in_a_database_file(tmp_path, defaults):
    url = f"sqlite:///{(tmp_path / 'db' / 'audit.db').as_posix()}"
    first = create_db_engine(url)
    SqlAlchemyRuleRepository(first).seed_missing(defaults)
    first.dispose()
    second = create_db_engine(url)
    try:
        assert SqlAlchemyRuleRepository(second).get_rules() == defaults
    finally:
        second.dispose()


def test_rules_table_has_no_personal_data_columns(engine, repo):
    columns = {c["name"] for c in inspect(engine).get_columns("rules")}
    assert columns == {"id", "rule_id", "position", "description", "target", "field", "operator",
                       "expected", "severity", "message", "item_codes", "enabled"}


def test_rule_store_holds_only_rule_definitions_after_audits(seeded, engine):
    secret_patient = "TC-12345678901"
    patient_rx = Prescription("rx-9", secret_patient, TODAY, (PrescriptionItem("A", "Ahmet Yilmaz Ilac", 99),))
    AuditPrescriptionUseCase(seeded, RuleEngine(today=lambda: TODAY)).execute(patient_rx)
    connection = engine.raw_connection()
    try:
        dump = "\n".join(connection.driver_connection.iterdump())
    finally:
        connection.close()
    assert "positive-quantity" in dump
    assert secret_patient not in dump and "Ahmet" not in dump and "rx-9" not in dump


# ------------------------------------------------------------------ audits use the stored rules
def audit(repository, prescription):
    return AuditPrescriptionUseCase(repository, RuleEngine(today=lambda: TODAY)).execute(prescription)


def test_repository_is_a_drop_in_rule_provider_and_matches_json_results(seeded, defaults):
    class JsonProvider:
        def get_rules(self):
            return defaults

    for prescription in (rx(), rx(quantity=0), rx(quantity=99), rx(day=date(2026, 6, 16))):
        assert audit(seeded, prescription) == audit(JsonProvider(), prescription)


def test_database_edits_change_audit_results_without_code_or_file_changes(seeded):
    assert rule_ids(audit(seeded, rx(quantity=6))) == []
    seeded.upsert_rule(make_rule("max-item-quantity", operator="lte", expected=5, message="limit 5"))
    assert rule_ids(audit(seeded, rx(quantity=6))) == ["max-item-quantity"]

    assert rule_ids(audit(seeded, rx(quantity=0))) == ["positive-quantity"]
    seeded.set_enabled("positive-quantity", False)
    assert rule_ids(audit(seeded, rx(quantity=0))) == []  # disabled rules are not evaluated

    seeded.upsert_rule(make_rule("custom-dosage", field="dosage", operator="exists", expected=True,
                                 severity="warning", message="doz?"))
    report = audit(seeded, rx(dosage=None))
    assert [(f.rule_id, f.severity, f.source) for f in report.findings] == [("custom-dosage", "warning", "local")]


def test_engine_skips_disabled_rules_even_if_a_provider_returns_them():
    disabled = make_rule("off", enabled=False)
    assert RuleEngine().evaluate(rx(quantity=0), [disabled]).findings == ()


def test_batch_use_case_with_stored_rules(seeded):
    use_case = BatchAuditUseCase(seeded, RuleEngine(today=lambda: TODAY))
    reports = use_case.execute([rx(), rx(quantity=0)])
    assert [r.passed for r in reports] == [True, False]


# ------------------------------------------------------------------ provider wiring
def _settings(monkeypatch, **values):
    base = {"_env_file": None, "rules_file": str(SAMPLE_RULES), "database_url": "sqlite://"}
    monkeypatch.setattr(dependencies, "get_settings", lambda: Settings(**{**base, **values}))
    monkeypatch.setattr(dependencies, "_get_rule_repository", ORIGINAL_GET_RULE_REPOSITORY)
    monkeypatch.setattr(dependencies, "_get_repository", ORIGINAL_GET_REPOSITORY)


def test_default_rule_provider_setting_is_the_database():
    assert Settings(_env_file=None).rule_provider == "db"


def test_db_provider_is_seeded_from_the_rules_file_and_shared(monkeypatch, defaults):
    _settings(monkeypatch)
    provider = dependencies._rule_provider()
    assert isinstance(provider, SqlAlchemyRuleRepository)
    assert provider is dependencies._rule_provider()
    assert provider.get_rules() == defaults
    assert dependencies.get_batch_audit_use_case()._rule_provider is provider


def test_db_edits_survive_repeated_wiring_calls(monkeypatch):
    _settings(monkeypatch)
    dependencies._rule_provider().set_enabled("positive-quantity", False)
    assert "positive-quantity" not in [r.rule_id for r in dependencies._rule_provider().get_rules()]


def test_json_and_mock_providers_still_work(monkeypatch):
    _settings(monkeypatch, rule_provider="json")
    assert isinstance(dependencies._rule_provider(), JsonFileRuleProvider)
    _settings(monkeypatch, rule_provider="mock")
    assert isinstance(dependencies._rule_provider(), MockRuleProvider)
    _settings(monkeypatch, rule_provider="xml")
    with pytest.raises(ValueError):
        dependencies._rule_provider()


def test_db_provider_falls_back_to_the_rules_file_when_no_database_is_configured(monkeypatch):
    _settings(monkeypatch, database_url="")
    assert dependencies._get_rule_repository() is None
    assert isinstance(dependencies._rule_provider(), JsonFileRuleProvider)


def test_seeding_survives_a_missing_rules_file_when_the_store_already_has_rules(monkeypatch, defaults, tmp_path):
    _settings(monkeypatch)
    dependencies._rule_provider()  # seeds the shared in-memory database
    dependencies._rule_repository_cache.clear()  # simulate a restart without the rules file
    _settings(monkeypatch, rules_file=str(tmp_path / "gone.json"))
    assert dependencies._get_rule_repository().get_rules() == defaults


def test_unavailable_database_fails_closed_and_is_retried(monkeypatch):
    _settings(monkeypatch)
    real = dependencies.SqlAlchemyRuleRepository
    calls = []

    def flaky(engine):
        calls.append(1)
        if len(calls) == 1:
            raise RuleStorageError("down")
        return real(engine)

    monkeypatch.setattr(dependencies, "SqlAlchemyRuleRepository", flaky)
    with pytest.raises(RuleStorageError):
        dependencies._rule_provider()
    assert dependencies._rule_provider().get_rules()  # recovered, failure was not cached
    assert len(calls) == 2


def test_invalid_database_url_fails_fast_for_rules_too(monkeypatch):
    _settings(monkeypatch, database_url="definitely not a url")
    with pytest.raises(ValueError):
        dependencies._rule_provider()


def test_initialize_storage_seeds_early_and_tolerates_outages(monkeypatch, defaults):
    _settings(monkeypatch)
    dependencies.initialize_storage()
    assert dependencies._rule_repository_cache and dependencies._repository_cache
    assert dependencies._get_rule_repository().get_rules() == defaults

    def down():
        raise RuleStorageError("down")

    monkeypatch.setattr(dependencies, "_get_rule_repository", down)
    dependencies.initialize_storage()  # must not raise


def test_application_startup_runs_the_storage_initialization(monkeypatch):
    _settings(monkeypatch)
    with TestClient(app):
        assert dependencies._rule_repository_cache  # seeded by the lifespan hook before any request


# ------------------------------------------------------------------ API end to end
def check_payload(quantity=0, rid="rx-1"):
    return {"prescription_id": rid, "patient_id": "TC-12345678901", "prescribed_at": "2026-06-01",
            "items": [{"item_code": "A", "item_name": "Ahmet Yilmaz Ilac", "quantity": quantity, "dosage": "1x1"}]}


def test_api_audits_with_database_rules_and_records_history(monkeypatch):
    _settings(monkeypatch)
    client = TestClient(app)
    first = client.post("/v1/prescriptions/check", json=check_payload(quantity=0))
    assert first.status_code == 200
    assert "positive-quantity" in [f["rule_id"] for f in first.json()["findings"]]
    assert first.headers["x-audit-id"]

    dependencies._get_rule_repository().set_enabled("positive-quantity", False)  # DB-side change
    second = client.post("/v1/prescriptions/check", json=check_payload(quantity=0, rid="rx-2"))
    assert "positive-quantity" not in [f["rule_id"] for f in second.json()["findings"]]

    history = client.get("/v1/audits").json()["audits"]
    assert [a["source"] for a in history] == ["single", "single"]
    detail = client.get(f"/v1/audits/{history[1]['audit_id']}").json()
    assert detail["prescriptions"][0]["findings"][0]["source"] == "local"
    for text in (json.dumps(detail), json.dumps(history)):
        assert "TC-12345678901" not in text and "Ahmet" not in text


def test_api_upload_and_batch_use_database_rules(monkeypatch):
    _settings(monkeypatch)
    dependencies._rule_provider().upsert_rule(make_rule("max-item-quantity", operator="lte", expected=2, message="limit 2"))
    client = TestClient(app)
    batch = client.post("/v1/prescriptions/batch-check", json={"prescriptions": [check_payload(quantity=3)]})
    assert [f["rule_id"] for f in batch.json()["results"][0]["findings"]] == ["max-item-quantity"]
    upload = client.post("/v1/prescriptions/upload",
                         files={"file": ("a.json", json.dumps([check_payload(quantity=3)]), "application/json")})
    assert upload.json()["error_prescriptions"] == 1 and upload.json()["audit_id"]


def test_api_returns_503_and_checks_nothing_when_the_rule_store_is_down(monkeypatch):
    _settings(monkeypatch)

    def down():
        raise RuleStorageError("SELECT secret FROM rules")

    monkeypatch.setattr(dependencies, "_get_rule_repository", down)
    client = TestClient(app)
    for response in (
        client.post("/v1/prescriptions/check", json=check_payload()),
        client.post("/v1/prescriptions/batch-check", json={"prescriptions": [check_payload()]}),
        client.post("/v1/prescriptions/upload", files={"file": ("a.json", json.dumps([check_payload()]))}),
    ):
        assert response.status_code == 503
        assert response.json() == {"detail": "Rule store is unavailable; audit could not be completed"}
    assert client.get("/health").status_code == 200  # the service itself stays up
