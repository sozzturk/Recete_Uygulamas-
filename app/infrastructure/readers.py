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
                    "diagnosis_codes": _split_codes(row.get("diagnosis_codes")),
                    "report_code": row.get("report_code") or None,
                    "has_report": row.get("has_report") or None,
                    "items": [],
                },
            )
            if record["patient_id"] != _required(row, "patient_id"):
                raise ValueError(f"Inconsistent patient_id for prescription '{prescription_id}'")
            if record["prescribed_at"] != _required(row, "prescribed_at"):
                raise ValueError(f"Inconsistent prescribed_at for prescription '{prescription_id}'")
            if record["diagnosis_codes"] != _split_codes(row.get("diagnosis_codes")):
                raise ValueError(f"Inconsistent diagnosis_codes for prescription '{prescription_id}'")
            if record["report_code"] != (row.get("report_code") or None):
                raise ValueError(f"Inconsistent report_code for prescription '{prescription_id}'")
            if record["has_report"] != (row.get("has_report") or None):
                raise ValueError(f"Inconsistent has_report for prescription '{prescription_id}'")
            record["items"].append(
                {
                    "item_code": row.get("item_code") or None,
                    "item_name": _required(row, "item_name"),
                    "quantity": _required(row, "quantity"),
                    "dosage": row.get("dosage") or None,
                    "daily_dose": row.get("daily_dose") or None,
                    "usage_days": row.get("usage_days") or None,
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
                daily_dose=_optional_float(item.get("daily_dose")),
                usage_days=_optional_int(item.get("usage_days")),
            )
            for item in record["items"]
        )
        return Prescription(
            prescription_id=str(record["prescription_id"]),
            patient_id=str(record["patient_id"]),
            prescribed_at=date.fromisoformat(str(record["prescribed_at"])),
            items=items,
            diagnosis_codes=_codes_from(record.get("diagnosis_codes")),
            report_code=_optional_text(record.get("report_code")),
            has_report=_optional_bool(record.get("has_report")),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("Invalid prescription record") from exc


def _required(row: dict[str, Any], key: str) -> str:
    value = row.get(key)
    if value is None or value == "":
        raise ValueError(f"Missing required field: {key}")
    return value


def _split_codes(value: str | None) -> list[str]:
    """CSV cell like ``"E11.9;I10"`` -> ``["E11.9", "I10"]``."""
    return [part.strip() for part in (value or "").split(";") if part.strip()]


def _codes_from(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str) or not isinstance(value, (list, tuple)):
        raise ValueError("diagnosis_codes must be a list")
    return tuple(str(code).strip() for code in value if str(code).strip())


def _optional_text(value: Any) -> str | None:
    text = None if value is None else str(value).strip()
    return text or None


def _optional_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
        raise ValueError("Expected an integer")
    return int(value)


def _optional_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError("Expected a number")
    return float(str(value).replace(",", ".")) if isinstance(value, str) else float(value)


def _optional_bool(value: Any) -> bool:
    if value is None or value == "":
        return False
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("true", "1", "yes", "evet", "var"):
        return True
    if text in ("false", "0", "no", "hayir", "hayır", "yok"):
        return False
    raise ValueError("Expected a boolean")
