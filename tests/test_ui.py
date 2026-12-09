import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api import dependencies
from app.application.use_cases import BatchAuditUseCase, UploadAuditUseCase
from app.core.rule_engine import RuleEngine
from app.infrastructure.rule_providers import JsonFileRuleProvider
from app.infrastructure.sut_providers import MockSutRuleProvider
from app.main import app

ROOT = Path(__file__).resolve().parents[1]
UI_DIR = ROOT / "app" / "api" / "ui"
client = TestClient(app)


# ------------------------------------------------------------ page and assets
def test_ui_page_returns_html_with_core_elements():
    response = client.get("/ui")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    html = response.text
    for element_id in (
        "upload-form", "file-input", "count-total", "count-passed", "count-error",
        "count-warning", "prescription-list", "status",
    ):
        assert f'id="{element_id}"' in html
    assert 'accept=".json,.csv"' in html
    assert 'data-filter="severity"' in html and 'data-filter="source"' in html
    assert "Eczacı" in html


def test_ui_page_sets_restrictive_security_headers():
    headers = client.get("/ui").headers
    assert "script-src 'self'" in headers["content-security-policy"]
    assert headers["cache-control"] == "no-store"
    assert headers["x-content-type-options"] == "nosniff"


def test_root_redirects_to_ui():
    response = client.get("/", follow_redirects=False)
    assert response.status_code in (302, 307)
    assert response.headers["location"] == "/ui"
    assert client.get("/").status_code == 200  # redirect target is served


def test_assets_are_served_and_page_references_them():
    html = client.get("/ui").text
    for path, kind in (("/ui/assets/ui.css", "css"), ("/ui/assets/ui.js", "javascript")):
        assert path in html
        response = client.get(path)
        assert response.status_code == 200
        assert kind in response.headers["content-type"]


def test_ui_does_not_change_existing_api_and_is_hidden_from_openapi():
    assert client.get("/health").json() == {"status": "ok"}
    paths = client.get("/openapi.json").json()["paths"]
    assert "/ui" not in paths and "/" not in paths
    for path in ("/v1/prescriptions/check", "/v1/prescriptions/batch-check", "/v1/prescriptions/upload"):
        assert path in paths


# ------------------------------------------------------------ privacy / safety hygiene
@pytest.mark.parametrize("name", ["ui.js", "index.html"])
@pytest.mark.parametrize(
    "forbidden",
    ["console.", "localStorage", "sessionStorage", "innerHTML", "outerHTML", "document.write", "eval(", "indexedDB", "document.cookie"],
)
def test_ui_sources_do_not_log_store_or_inject_html(name, forbidden):
    assert forbidden not in (UI_DIR / name).read_text(encoding="utf-8")


def test_ui_has_no_inline_scripts_or_external_resources():
    html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    assert not re.search(r"<script(?![^>]*\bsrc=)", html)
    assert "http://" not in html and "https://" not in html
    assert "onclick=" not in html


# ------------------------------------------------------------ contract with the upload API
@pytest.fixture
def override():
    def batch():
        return BatchAuditUseCase(
            JsonFileRuleProvider(ROOT / "data" / "sample_rules.json"),
            RuleEngine(),
            MockSutRuleProvider(),
        )

    app.dependency_overrides[dependencies.get_upload_audit_use_case] = lambda: UploadAuditUseCase(batch())
    yield
    app.dependency_overrides.clear()


def test_upload_response_has_every_field_the_ui_reads(override):
    record = {
        "prescription_id": "rx-1", "patient_id": "p-1", "prescribed_at": "2020-01-01",
        "items": [{"item_code": "A", "item_name": "X", "quantity": 0}],
    }
    response = client.post(
        "/v1/prescriptions/upload", files={"file": ("a.json", json.dumps(record), "application/json")}
    )
    body = response.json()
    js = (UI_DIR / "ui.js").read_text(encoding="utf-8")
    for key in ("total_prescriptions", "passed_prescriptions", "error_prescriptions", "warning_prescriptions", "prescriptions"):
        assert key in body and key in js
    rx = body["prescriptions"][0]
    for key in ("prescription_id", "passed", "findings"):
        assert key in rx and key in js
    for key in ("severity", "source", "rule_id", "message", "item_code"):
        assert key in rx["findings"][0] and key in js
    assert {f["source"] for f in rx["findings"]} == {"local", "sut_service"}


@pytest.mark.parametrize(
    ("name", "content", "status"),
    [("a.txt", "x", 400), ("a.json", "{bad", 422)],
)
def test_upload_error_statuses_are_the_ones_the_ui_explains(name, content, status):
    assert client.post("/v1/prescriptions/upload", files={"file": (name, content)}).status_code == status
    js = (UI_DIR / "ui.js").read_text(encoding="utf-8")
    for code in (400, 413, 422, 503):
        assert f"case {code}:" in js


# ------------------------------------------------------------ client-side logic (needs Node)
HARNESS = r"""
const ui = require(process.argv[2]);
const assert = require('assert');
const f = (severity, source, rule) => ({ severity, source, rule_id: rule, message: 'm', item_code: null });
const rxs = [
  { prescription_id: 'clean', passed: true, findings: [] },
  { prescription_id: 'a', passed: false, findings: [f('error', 'local', 'r1'), f('warning', 'sut_service', 'r2')] },
  { prescription_id: 'b', passed: true, findings: [f('warning', 'local', 'r3')] },
  { prescription_id: 'c', passed: false, findings: [f('error', 'sut_service', 'r4')] },
];
const ids = (filters) => ui.filterPrescriptions(rxs, filters).map(r => r.prescription.prescription_id + ':' + r.findings.map(x => x.rule_id).join('+'));

// "Tümü": everything, including prescriptions without findings
assert.deepStrictEqual(ids({ severity: [], source: [] }), ['clean:', 'a:r1+r2', 'b:r3', 'c:r4']);
// single filters
assert.deepStrictEqual(ids({ severity: ['error'], source: [] }), ['a:r1', 'c:r4']);
assert.deepStrictEqual(ids({ severity: [], source: ['sut_service'] }), ['a:r2', 'c:r4']);
assert.deepStrictEqual(ids({ severity: [], source: ['local'] }), ['a:r1', 'b:r3']);
// combined (AND between groups, OR within a group)
assert.deepStrictEqual(ids({ severity: ['warning'], source: ['local'] }), ['b:r3']);
assert.deepStrictEqual(ids({ severity: ['error'], source: ['sut_service'] }), ['c:r4']);
assert.deepStrictEqual(ids({ severity: ['error', 'warning'], source: ['sut_service'] }), ['a:r2', 'c:r4']);
assert.deepStrictEqual(ids({ severity: ['error'], source: ['local', 'sut_service'] }), ['a:r1', 'c:r4']);
// no match
assert.deepStrictEqual(ids({ severity: ['warning'], source: ['sut_service'], }).length, 1);
assert.deepStrictEqual(ids({ severity: ['error'], source: ['sut_service'] }).includes('a:r1'), false);

// toggling
assert.deepStrictEqual(ui.toggleFilter([], 'error'), ['error']);
assert.deepStrictEqual(ui.toggleFilter(['error'], 'warning'), ['error', 'warning']);
assert.deepStrictEqual(ui.toggleFilter(['error', 'warning'], 'error'), ['warning']);
assert.deepStrictEqual(ui.toggleFilter(['error', 'warning'], null), []);

// messages and client-side validation
for (const s of [400, 413, 422, 503, 500]) assert.ok(ui.describeUploadError(s).length > 10);
assert.ok(ui.describeUploadError(422).includes('geçersiz'));
assert.ok(ui.describeUploadError(500).includes('500'));
assert.strictEqual(ui.validateFile({ name: 'a.CSV', size: 10 }), null);
assert.strictEqual(ui.validateFile({ name: 'a.json', size: 10 }), null);
assert.strictEqual(ui.validateFile({ name: 'a.json', size: 6 * 1024 * 1024 }), ui.describeUploadError(413));
assert.strictEqual(ui.validateFile({ name: 'a.txt', size: 1 }), ui.describeUploadError(400));
assert.ok(ui.validateFile(undefined));
console.log('ok');
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not installed")
def test_client_side_filter_and_error_logic(tmp_path):
    harness = tmp_path / "harness.js"
    harness.write_text(HARNESS, encoding="utf-8")
    result = subprocess.run(
        ["node", str(harness), str(UI_DIR / "ui.js")], capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


# ------------------------------------------------------------ file format selection
def test_ui_offers_standard_and_export_formats_and_sends_the_choice():
    html = client.get("/ui").text
    assert 'id="format-select"' in html
    assert 'value="standard" selected' in html and 'value="export"' in html
    js = (UI_DIR / "ui.js").read_text(encoding="utf-8")
    assert "/v1/prescriptions/upload?format=" in js


FORMAT_HARNESS = r"""
const ui = require(process.argv[2]);
const assert = require('assert');
const ok = (name, format) => ui.validateFile({ name, size: 10 }, format);
// default and "standard" behave as before
assert.strictEqual(ok('a.json'), null);
assert.strictEqual(ok('a.CSV', 'standard'), null);
assert.ok(ok('a.txt'));
assert.ok(ok('a.tsv', 'standard'));
// export format
for (const name of ['a.csv', 'a.TXT', 'a.tsv']) assert.strictEqual(ok(name, 'export'), null);
assert.ok(ok('a.json', 'export'));
assert.ok(ok('noextension', 'export'));
assert.ok(ok('.csv.exe', 'export'));
// messages name the accepted types of the chosen format
assert.ok(ui.describeUploadError(400, 'export').includes('.tsv'));
assert.ok(ui.describeUploadError(400, 'standard').includes('.json'));
assert.ok(ui.describeUploadError(400).includes('.json'));
assert.ok(ui.describeUploadError(400, 'unknown-format').includes('.json'));
assert.strictEqual(ui.validateFile({ name: 'a.txt', size: 6 * 1024 * 1024 }, 'export'), ui.describeUploadError(413));
console.log('ok');
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not installed")
def test_client_side_validation_is_format_aware(tmp_path):
    harness = tmp_path / "format_harness.js"
    harness.write_text(FORMAT_HARNESS, encoding="utf-8")
    result = subprocess.run(["node", str(harness), str(UI_DIR / "ui.js")], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"
