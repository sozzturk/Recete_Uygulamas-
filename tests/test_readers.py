import json

from app.infrastructure.readers import CsvPrescriptionReader, JsonPrescriptionReader


def test_json_reader_loads_prescription(tmp_path):
    path = tmp_path / "prescription.json"
    path.write_text(
        json.dumps(
            {
                "prescription_id": "rx-1",
                "patient_id": "p-1",
                "prescribed_at": "2026-01-02",
                "items": [{"item_code": "d-1", "item_name": "İlaç", "quantity": 2}],
            }
        ),
        encoding="utf-8",
    )

    result = JsonPrescriptionReader().read(path)

    assert len(result) == 1
    assert result[0].items[0].quantity == 2


def test_csv_reader_groups_items_by_prescription(tmp_path):
    path = tmp_path / "prescriptions.csv"
    path.write_text(
        "prescription_id,patient_id,prescribed_at,item_code,item_name,quantity,dosage\n"
        "rx-1,p-1,2026-01-02,d-1,Ilac,2,1x1\n"
        "rx-1,p-1,2026-01-02,d-2,Ilac2,1,1x2\n",
        encoding="utf-8",
    )

    result = CsvPrescriptionReader().read(path)

    assert len(result) == 1
    assert len(result[0].items) == 2


import pytest


def test_json_reader_loads_list_of_prescriptions(tmp_path):
    record = {
        "prescription_id": "rx-1",
        "patient_id": "p-1",
        "prescribed_at": "2026-01-02",
        "items": [{"item_code": "d-1", "item_name": "İlaç", "quantity": 2}],
    }
    path = tmp_path / "list.json"
    path.write_text(json.dumps([record, {**record, "prescription_id": "rx-2"}]), encoding="utf-8")

    result = JsonPrescriptionReader().read(path)

    assert [rx.prescription_id for rx in result] == ["rx-1", "rx-2"]


@pytest.mark.parametrize(
    "record",
    [
        {"prescription_id": "rx-1", "patient_id": "p", "prescribed_at": "not-a-date", "items": []},
        {"prescription_id": "rx-1", "patient_id": "p", "prescribed_at": "2026-01-02"},
        {
            "prescription_id": "rx-1",
            "patient_id": "p",
            "prescribed_at": "2026-01-02",
            "items": [{"item_name": "X", "quantity": "abc"}],
        },
    ],
)
def test_json_reader_rejects_invalid_records(tmp_path, record):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(record), encoding="utf-8")

    with pytest.raises(ValueError):
        JsonPrescriptionReader().read(path)


def test_json_reader_rejects_non_object_entries(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text("[1, 2]", encoding="utf-8")

    with pytest.raises(ValueError):
        JsonPrescriptionReader().read(path)


def test_csv_reader_handles_multiple_prescriptions_bom_and_empty_item_code(tmp_path):
    path = tmp_path / "prescriptions.csv"
    path.write_text(
        "prescription_id,patient_id,prescribed_at,item_code,item_name,quantity,dosage\n"
        "rx-1,p-1,2026-01-02,d-1,Ilac,2,1x1\n"
        "rx-2,p-2,2026-01-03,,Ilac2,1,\n",
        encoding="utf-8-sig",
    )

    result = CsvPrescriptionReader().read(path)

    assert [rx.prescription_id for rx in result] == ["rx-1", "rx-2"]
    assert result[1].items[0].item_code is None
    assert result[1].items[0].dosage is None


@pytest.mark.parametrize(
    "body",
    [
        "rx-1,p-1,2026-01-02,d-1,Ilac,2,\nrx-1,p-9,2026-01-02,d-2,Ilac2,1,\n",  # patient mismatch
        "rx-1,p-1,2026-01-02,d-1,Ilac,2,\nrx-1,p-1,2026-01-05,d-2,Ilac2,1,\n",  # date mismatch
        "rx-1,p-1,2026-01-02,d-1,Ilac,abc,\n",  # bad quantity
        "rx-1,p-1,2026-13-45,d-1,Ilac,1,\n",  # bad date
        "rx-1,p-1,2026-01-02,d-1,,1,\n",  # missing item_name
    ],
)
def test_csv_reader_rejects_invalid_rows(tmp_path, body):
    path = tmp_path / "bad.csv"
    path.write_text(
        "prescription_id,patient_id,prescribed_at,item_code,item_name,quantity,dosage\n" + body,
        encoding="utf-8",
    )

    with pytest.raises(ValueError):
        CsvPrescriptionReader().read(path)
