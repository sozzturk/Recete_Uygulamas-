import csv
import io
import json
from datetime import date
from pathlib import Path
from typing import Any

from app.core.models import Prescription, PrescriptionItem


class JsonPrescriptionReader:
    def read(self, path: str | Path) -> list[Prescription]:
        return self.parse(Path(path).read_bytes())

    def parse(self, content: bytes) -> list[Prescription]:
        payload = json.loads(content.decode("utf-8-sig"))
        records = payload if isinstance(payload, list) else [payload]
        if not all(isinstance(record, dict) for record in records):
            raise ValueError("JSON prescription data must be an object or a list of objects")
        return [_prescription_from_dict(record) for record in records]


class CsvPrescriptionReader:
    def read(self, path: str | Path) -> list[Prescription]:
        return self.parse(Path(path).read_bytes())

    def parse(self, content: bytes) -> list[Prescription]:
        text = content.decode("utf-8-sig")
        try:
            rows = list(csv.DictReader(io.StringIO(text, newline="")))
        except csv.Error as exc:
            raise ValueError("Invalid CSV content") from exc
        grouped: dict[str, dict[str, Any]] = {}
        for row in rows:
            prescription_id = _required(row, "prescription_id")
            record = grouped.setdefault(
                prescription_id,
                {
                    "prescription_id": prescription_id,
                    "patient_id": _required(row, "patient_id"),
                    "prescribed_at": _required(row, "prescribed_at"),
                    "items": [],
                },
            )
            if record["patient_id"] != _required(row, "patient_id"):
                raise ValueError(f"Inconsistent patient_id for prescription '{prescription_id}'")
            if record["prescribed_at"] != _required(row, "prescribed_at"):
                raise ValueError(f"Inconsistent prescribed_at for prescription '{prescription_id}'")
            record["items"].append(
                {
                    "item_code": row.get("item_code") or None,
                    "item_name": _required(row, "item_name"),
                    "quantity": _required(row, "quantity"),
                    "dosage": row.get("dosage") or None,
                }
            )
        return [_prescription_from_dict(record) for record in grouped.values()]


def _prescription_from_dict(record: dict[str, Any]) -> Prescription:
    try:
        items = tuple(
            PrescriptionItem(
                item_code=item.get("item_code"),
                item_name=str(item["item_name"]),
                quantity=float(item["quantity"]),
                dosage=item.get("dosage"),
            )
            for item in record["items"]
        )
        return Prescription(
            prescription_id=str(record["prescription_id"]),
            patient_id=str(record["patient_id"]),
            prescribed_at=date.fromisoformat(str(record["prescribed_at"])),
            items=items,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("Invalid prescription record") from exc


def _required(row: dict[str, Any], key: str) -> str:
    value = row.get(key)
    if value is None or value == "":
        raise ValueError(f"Missing required field: {key}")
    return value
