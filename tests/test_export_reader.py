import logging
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api import dependencies
from app.application.use_cases import BatchAuditUseCase, UploadAuditUseCase
from app.core.rule_engine import RuleEngine
from app.infrastructure.export_reader import (
    ExportPrescriptionReader,
    decode_export,
    fold,
    parse_date,
    parse_days,
    parse_flag,
    parse_number,
    split_icd_codes,
)
from app.infrastructure.rule_providers import JsonFileRuleProvider
from app.infrastructure.sut_providers import MockSutRuleProvider
from app.main import app

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "data" / "sample_export.csv"
HEADER = "Reçete No;Hasta No;Düzenlenme Tarihi;ICD Kodu;Rapor No;İlaç Kodu;İlaç Adı;Adet;Doz;Günlük Doz;Kullanım Süresi (Gün)"


def parse(text: str, **kwargs):
    return ExportPrescriptionReader(**kwargs).parse(text.encode("utf-8"))


def one(text: str, **kwargs):
    (result,) = parse(text, **kwargs)
    return result


# ------------------------------------------------------------------ normalizers
@pytest.mark.parametrize(
    ("raw", "expected"),
    [("Kullanım Süresi (Gün)", "kullanim suresi gun"), ("İLAÇ ADI", "ilac adi"), ("Düzenlenme_Tarihi", "duzenlenme tarihi"), ("  Reçete  No ", "recete no")],
)
def test_fold_normalizes_headers(raw, expected):
    assert fold(raw) == expected


@pytest.mark.parametrize(
    "raw",
    ["2026-12-07", "07.12.2026", "7.12.2026", "07/12/2026", "07-12-2026", "20261207", "2026/12/07", "07.12.2026 14:30", "2026-12-07T09:05:10", "07.12.2026 14:30:59"],
)
def test_parse_date_accepts_common_export_formats(raw):
    assert parse_date(raw) == date(2026, 12, 7)


@pytest.mark.parametrize("raw", ["", "31.02.2026", "2026-13-01", "12/2026", "yarin", "07.12.26"])
def test_parse_date_rejects_invalid_values(raw):
    with pytest.raises(ValueError):
        parse_date(raw)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("2", 2), ("1,5", 1.5), ("1.5", 1.5), ("1.234,5", 1234.5), ("1,234.5", 1234.5), ("1.234.567", 1234567), (" 3 ", 3), ("-2", -2)],
)
def test_parse_number_handles_decimal_comma_and_thousands(raw, expected):
    assert parse_number(raw) == expected


@pytest.mark.parametrize("raw", ["abc", "nan", "inf", "1e3", "1,2,3x", "--1"])
def test_parse_number_rejects_garbage(raw):
    with pytest.raises(ValueError):
        parse_number(raw)


@pytest.mark.parametrize(
    ("raw", "days"),
    [("10", 10), ("10 gün", 10), ("10 GUN", 10), ("5g", 5), ("2 hafta", 14), ("1 ay", 30), ("7 days", 7)],
)
def test_parse_days_understands_units(raw, days):
    assert parse_days(raw) == days


@pytest.mark.parametrize("raw", ["", "gün", "10 saat", "-3", "1,5"])
def test_parse_days_rejects_invalid(raw):
    with pytest.raises(ValueError):
        parse_days(raw)


def test_parse_flag_and_icd_splitting():
    assert [parse_flag(v) for v in ("Evet", "VAR", "E", "Hayır", "yok", "0", "R-1")] == [True, True, True, False, False, False, None]
    assert split_icd_codes("e11.9; i10 | E11.9, k21.") == ["E11.9", "I10", "K21"]
    assert split_icd_codes(" ;, ") == []


# ------------------------------------------------------------------ column mapping
def test_turkish_headers_map_to_core_models():
    rx = one(f"{HEADER}\n2600001;H-1;07.12.2026;E11.9;R-9;INS-001;Insulin;2;1x2;2;30 gün\n")
    item = rx.items[0]
    assert (rx.prescription_id, rx.patient_id, rx.prescribed_at) == ("2600001", "H-1", date(2026, 12, 7))
    assert rx.diagnosis_codes == ("E11.9",) and (rx.report_code, rx.has_report) == ("R-9", True)
    assert (item.item_code, item.item_name, item.quantity) == ("INS-001", "Insulin", 2.0)
    assert (item.dosage, item.daily_dose, item.usage_days) == ("1x2", 2.0, 30)


def test_standard_english_headers_also_work():
    text = "prescription_id,patient_id,prescribed_at,item_code,item_name,quantity,usage_days\nrx-1,p-1,2026-12-07,A,X,1,5\n"
    rx = one(text)
    assert (rx.prescription_id, rx.items[0].usage_days) == ("rx-1", 5)


def test_headers_are_case_diacritic_and_punctuation_insensitive():
    text = "RECETE_NO;hasta-no;DÜZENLENME TARİHİ;ilac KODU;adet\nr1;p1;07.12.2026;A;1\n"
    assert one(text).items[0].item_code == "A"


def test_custom_column_map_extends_aliases():
    text = "Protokol;Hasta;Tarih;Barkod;Ad;Miktar\nr1;p1;07.12.2026;A;X;3\n"
    with pytest.raises(ValueError, match="missing required columns"):
        parse(text)  # "Protokol" is not a known alias
    rx = one(text, column_map={"prescription_id": ["Protokol"]})
    assert (rx.prescription_id, rx.items[0].quantity) == ("r1", 3.0)


def test_column_map_rejects_unknown_fields():
    with pytest.raises(ValueError):
        ExportPrescriptionReader(column_map={"nonsense": ["x"]})


def test_extra_columns_are_ignored_and_first_duplicate_column_wins():
    text = "Reçete No;Adet;Kutu;Tarih;İlaç Kodu;Notlar\nr1;2;9;07.12.2026;A;herhangi\n"
    assert one(text).items[0].quantity == 2.0


@pytest.mark.parametrize("delimiter", [";", ",", "\t", "|"])
def test_delimiter_is_auto_detected(delimiter):
    cells = [["Recete No", "Tarih", "Ilac Kodu", "Adet"], ["r1", "07.12.2026", "A", "1"]]
    text = "\n".join(delimiter.join(row) for row in cells) + "\n"
    assert one(text).prescription_id == "r1"


def test_quoted_fields_may_contain_other_delimiters():
    rx = one(f'{HEADER}\nr1;p1;07.12.2026;"E10, I10";R-1;A;"Ilac; adi";1;;;\n')
    assert rx.diagnosis_codes == ("E10", "I10") and rx.items[0].item_name == "Ilac; adi"


def test_bom_crlf_blank_lines_and_leading_blank_lines_are_tolerated():
    text = "\ufeff\r\n\r\nRecete No;Tarih;Ilac Kodu;Adet\r\n\r\nr1;07.12.2026;A;1\r\n\r\n"
    assert [rx.prescription_id for rx in parse(text)] == ["r1"]


def test_windows_1254_encoded_export_is_decoded():
    raw = "Reçete No;Düzenlenme Tarihi;İlaç Kodu;İlaç Adı;Adet\nr1;07.12.2026;A;Ağrı kesici şurup;1\n".encode("cp1254")
    rx = ExportPrescriptionReader().parse(raw)[0]
    assert rx.items[0].item_name == "Ağrı kesici şurup"


def test_undecodable_bytes_are_rejected():
    with pytest.raises(ValueError, match="encoding"):
        decode_export(b"\x81\x8d\x8f")


def test_read_path_and_parse_bytes_are_equivalent(tmp_path):
    path = tmp_path / "export.csv"
    path.write_bytes(SAMPLE.read_bytes())
    reader = ExportPrescriptionReader()
    assert reader.read(path) == reader.parse(path.read_bytes())


# ------------------------------------------------------------------ grouping / normalization
def test_prescription_level_cells_may_appear_only_on_first_row():
    text = f"{HEADER}\nr1;p1;07.12.2026;J06.9;;A;X;1;;;\nr1;;;;;B;Y;2;;;\n"
    rx = one(text)
    assert [i.item_code for i in rx.items] == ["A", "B"]
    assert (rx.patient_id, rx.prescribed_at, rx.diagnosis_codes) == ("p1", date(2026, 12, 7), ("J06.9",))


def test_icd_codes_are_united_and_deduplicated_across_rows():
    text = f"{HEADER}\nr1;p1;07.12.2026;e11.9;;A;X;1;;;\nr1;p1;07.12.2026;E11.9, I10;;B;Y;1;;;\n"
    assert one(text).diagnosis_codes == ("E11.9", "I10")


def test_report_can_be_a_code_or_a_yes_no_flag():
    base = f"{HEADER}\nr1;p1;07.12.2026;;{{}};A;X;1;;;\n"
    assert (one(base.format("R-7")).report_code, one(base.format("R-7")).has_report) == ("R-7", True)
    flagged = one(base.format("Evet"))
    assert (flagged.report_code, flagged.has_report) == (None, True)
    no_report = one(base.format("Hayır"))
    assert (no_report.report_code, no_report.has_report) == (None, False)


def test_dose_is_derived_from_dosage_text_only_when_daily_dose_missing():
    text = f"{HEADER}\nr1;p1;07.12.2026;;;A;X;1;2x3;;\nr1;p1;07.12.2026;;;B;Y;1;2x3;5;\nr1;p1;07.12.2026;;;C;Z;1;sabah;;\n"
    assert [i.daily_dose for i in one(text).items] == [6.0, 5.0, None]


def test_safe_defaults_for_missing_optional_values():
    rx = one("Recete No;Tarih;Ilac Kodu;Adet\nr1;07.12.2026;A;\n")
    item = rx.items[0]
    assert rx.patient_id == "" and rx.diagnosis_codes == () and (rx.report_code, rx.has_report) == (None, False)
    assert item.quantity == 0.0 and item.item_name == "A"  # name falls back to code
    assert (item.dosage, item.daily_dose, item.usage_days) == (None, None, None)


def test_item_name_only_export_without_codes_is_accepted():
    item = one("Recete No;Tarih;Ilac Adi;Adet\nr1;07.12.2026;Aspirin;1\n").items[0]
    assert (item.item_code, item.item_name) == (None, "Aspirin")


# ------------------------------------------------------------------ malformed data
@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "empty"),
        ("   \n\n", "empty"),
        (f"{HEADER}\n", "no prescriptions"),
        ("Foo;Bar\n1;2\n", "missing required columns"),
        ("Recete No;Tarih;Adet\nr1;07.12.2026;1\n", "item_code|item_name"),
        (f"{HEADER}\n;p1;07.12.2026;;;A;X;1;;;\n", "missing prescription_id"),
        (f"{HEADER}\nr1;p1;31.02.2026;;;A;X;1;;;\n", "prescribed_at"),
        (f"{HEADER}\nr1;p1;07.12.2026;;;A;X;abc;;;\n", "quantity"),
        (f"{HEADER}\nr1;p1;07.12.2026;;;A;X;1;;x;\n", "daily_dose"),
        (f"{HEADER}\nr1;p1;07.12.2026;;;A;X;1;;;10 saat\n", "usage_days"),
        (f"{HEADER}\nr1;p1;;;;A;X;1;;;\n", "no date"),
        (f"{HEADER}\nr1;p1;07.12.2026;;;A;X;1;;;\nr1;p2;07.12.2026;;;B;Y;1;;;\n", "conflicting"),
        (f"{HEADER}\nr1;p1;07.12.2026;;;A;X;1;;;\nr1;p1;08.12.2026;;;B;Y;1;;;\n", "conflicting"),
        (f"{HEADER}\nr1;p1;07.12.2026;;R-1;A;X;1;;;\nr1;p1;07.12.2026;;R-2;B;Y;1;;;\n", "conflicting"),
    ],
)
def test_malformed_exports_raise_value_error(text, message):
    with pytest.raises(ValueError, match=message):
        parse(text)


def test_short_rows_are_padded_not_crashing():
    assert one("Recete No;Tarih;Ilac Kodu;Adet\nr1;07.12.2026;A\n").items[0].quantity == 0.0


# ------------------------------------------------------------------ privacy
SECRET_PATIENT = "TC-99887766554"
SECRET_RX = "RX-SECRET-42"


@pytest.mark.parametrize(
    "row",
    [
        f"{SECRET_RX};{SECRET_PATIENT};32.13.2026;;;A;X;1;;;",
        f"{SECRET_RX};{SECRET_PATIENT};07.12.2026;;;A;X;{SECRET_PATIENT};;;",
        f"{SECRET_RX};{SECRET_PATIENT};07.12.2026;;;A;X;1;;{SECRET_PATIENT};",
    ],
)
def test_error_messages_never_contain_cell_values(row):
    with pytest.raises(ValueError) as info:
        parse(f"{HEADER}\n{row}\n")
    assert SECRET_PATIENT not in str(info.value) and SECRET_RX not in str(info.value)


def test_conflict_messages_do_not_contain_prescription_or_patient_values():
    text = f"{HEADER}\n{SECRET_RX};{SECRET_PATIENT};07.12.2026;;;A;X;1;;;\n{SECRET_RX};OTHER-PATIENT;07.12.2026;;;B;Y;1;;;\n"
    with pytest.raises(ValueError) as info:
        parse(text)
    assert not any(s in str(info.value) for s in (SECRET_PATIENT, SECRET_RX, "OTHER-PATIENT"))


# ------------------------------------------------------------------ end to end with rules
def _sample_today():
    newest = max(rx.prescribed_at for rx in ExportPrescriptionReader().read(SAMPLE))
    return newest + timedelta(days=1)  # the day the sample was generated: independent of the real clock


def _use_case():
    today = _sample_today()
    return BatchAuditUseCase(
        JsonFileRuleProvider(ROOT / "data" / "sample_rules.json"),
        RuleEngine(today=lambda: today),
        MockSutRuleProvider(),
    )


def test_sample_export_is_audited_by_local_and_sut_rules():
    reports = _use_case().execute(ExportPrescriptionReader().read(SAMPLE))
    found = {r.prescription_id: sorted(f.rule_id for f in r.findings) for r in reports}
    assert found["2600001"] == [] and found["2600003"] == [] and found["2600006"] == []
    assert found["2600002"] == ["sut-icd-required-insulin", "sut-report-required-insulin"]
    assert found["2600004"] == ["sut-box-limit-antibiotic", "sut-max-usage-days-antibiotic", "sut-validity-antibiotic"]
    assert found["2600005"] == ["sut-dosage-required", "sut-max-total-dose-analgesic"]


# ------------------------------------------------------------------ API
@pytest.fixture
def client():
    app.dependency_overrides[dependencies.get_upload_audit_use_case] = lambda: UploadAuditUseCase(_use_case())
    yield TestClient(app)
    app.dependency_overrides.clear()


def _upload(client, name, content, fmt=None):
    url = "/v1/prescriptions/upload" + (f"?format={fmt}" if fmt else "")
    return client.post(url, files={"file": (name, content)})


def test_upload_with_export_format_returns_summary(client):
    response = _upload(client, "export.csv", SAMPLE.read_bytes(), "export")
    assert response.status_code == 200
    body = response.json()
    assert (body["total_prescriptions"], body["passed_prescriptions"]) == (6, 4)
    assert (body["error_prescriptions"], body["warning_prescriptions"]) == (2, 1)
    by_id = {p["prescription_id"]: p for p in body["prescriptions"]}
    assert {f["source"] for f in by_id["2600004"]["findings"]} == {"sut_service"}


@pytest.mark.parametrize("name", ["export.csv", "export.txt", "export.tsv", "EXPORT.TXT"])
def test_export_format_accepts_csv_txt_and_tsv(client, name):
    assert _upload(client, name, SAMPLE.read_bytes(), "export").status_code == 200


def test_export_format_rejects_json_and_other_extensions(client):
    for name in ("export.json", "export.xlsx", "export"):
        assert _upload(client, name, b"x", "export").status_code == 400


def test_default_and_standard_format_keep_their_behaviour(client):
    standard_csv = "prescription_id,patient_id,prescribed_at,item_code,item_name,quantity\nrx-1,p-1,2026-12-07,A,X,1\n"
    assert _upload(client, "a.csv", standard_csv).status_code == 200
    assert _upload(client, "a.csv", standard_csv, "standard").status_code == 200
    assert _upload(client, "a.txt", standard_csv).status_code == 400  # .txt only for export
    assert _upload(client, "a.json", "{bad").status_code == 422
    # the export reader understands the standard column names too
    assert _upload(client, "a.csv", standard_csv, "export").status_code == 200


def test_unknown_format_value_is_a_validation_error(client):
    assert _upload(client, "a.csv", SAMPLE.read_bytes(), "xml").status_code == 422


def test_malformed_export_returns_422_without_leaking_data(client, caplog):
    text = f"{HEADER}\n{SECRET_RX};{SECRET_PATIENT};99.99.2026;;;A;X;1;;;\n"
    with caplog.at_level(logging.DEBUG):
        response = _upload(client, "export.csv", text, "export")
    assert response.status_code == 422
    for secret in (SECRET_PATIENT, SECRET_RX):
        assert secret not in response.text and secret not in caplog.text


def test_empty_and_wrong_structure_exports_return_422(client):
    assert _upload(client, "e.csv", b"", "export").status_code == 422
    assert _upload(client, "e.csv", "Foo;Bar\n1;2\n", "export").status_code == 422
