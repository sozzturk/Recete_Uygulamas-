"""Reader for pharmacy-system *export* files (delimited text with custom column layout).

Differences from ``CsvPrescriptionReader`` (the standard format):
  - header names are matched flexibly (Turkish/English aliases, case/diacritics/punctuation
    insensitive) and can be extended through ``column_map``;
  - delimiter is auto-detected (``;`` ``,`` tab ``|``), encoding is UTF-8 (BOM ok) or Windows-1254;
  - values are normalized: ``dd.MM.yyyy`` dates, decimal commas, ICD lists, ``10 gün`` durations,
    yes/no report flags;
  - prescription-level cells may appear only on the first row of a prescription.

Error messages carry only row numbers and field names, never cell values (patient privacy).
"""

import csv
import io
import re
import unicodedata
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path

from app.core.models import Prescription, PrescriptionItem

# canonical field -> accepted header names (before normalization)
DEFAULT_COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "prescription_id": ("prescription_id", "recete no", "recete numarasi", "recete kodu", "e recete no", "erecete no"),
    "patient_id": ("patient_id", "hasta no", "hasta id", "hasta kodu", "hasta kimlik no"),
    "prescribed_at": ("prescribed_at", "duzenlenme tarihi", "recete tarihi", "duzenleme tarihi", "tarih"),
    "diagnosis_codes": ("diagnosis_codes", "icd", "icd kodu", "icd kodlari", "tani kodu", "tani kodlari", "teshis kodu", "teshis", "tani"),
    "report_code": ("report_code", "rapor no", "rapor kodu", "rapor bilgisi", "rapor", "raporlu", "rapor var mi", "has_report"),
    "item_code": ("item_code", "ilac kodu", "barkod", "urun kodu", "kalem kodu", "ilac barkodu"),
    "item_name": ("item_name", "ilac adi", "ilac", "urun adi", "kalem adi"),
    "quantity": ("quantity", "adet", "kutu", "kutu adedi", "miktar", "ilac adedi"),
    "dosage": ("dosage", "doz", "kullanim dozu", "kullanim sekli", "dozaj"),
    "daily_dose": ("daily_dose", "gunluk doz", "gunluk doz adedi", "gunluk kullanim"),
    "usage_days": ("usage_days", "kullanim suresi", "kullanim suresi gun", "kullanim gunu", "sure", "tedavi suresi", "gun"),
}
_REQUIRED = ("prescription_id", "prescribed_at", "quantity")
_DELIMITERS = ";\t|,"
_TRUE_TOKENS = {"evet", "var", "e", "true", "1", "yes", "y"}
_FALSE_TOKENS = {"hayir", "yok", "h", "false", "0", "no", "n"}
_DOSE_RE = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*[xX\u00d7*]\s*(\d+(?:[.,]\d+)?)\s*$")


# ----------------------------------------------------------------------- normalizers
def fold(text: str) -> str:
    """Lower-case, strip Turkish/other diacritics, keep letters and digits, collapse the rest."""
    text = text.replace("\u0130", "i").replace("\u0131", "i")  # İ, ı
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def parse_date(text: str) -> date:
    match = re.match(
        r"^\s*(?:(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})|(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})|(\d{4})(\d{2})(\d{2}))"
        r"(?:[ T]\d{1,2}:\d{2}(?::\d{2})?)?\s*$",
        text,
    )
    if not match:
        raise ValueError("unrecognized date")
    g = match.groups()
    if g[0]:
        year, month, day = g[0], g[1], g[2]
    elif g[3]:
        day, month, year = g[3], g[4], g[5]  # Turkish order: day first
    else:
        year, month, day = g[6], g[7], g[8]
    return date(int(year), int(month), int(day))  # ValueError on impossible dates


def parse_number(text: str) -> float:
    cleaned = re.sub(r"[\s\u00a0]", "", text)
    if "," in cleaned and "." in cleaned:  # last separator is the decimal one
        decimal = "," if cleaned.rfind(",") > cleaned.rfind(".") else "."
        thousands = "." if decimal == "," else ","
        cleaned = cleaned.replace(thousands, "").replace(decimal, ".")
    elif cleaned.count(",") + cleaned.count(".") > 1:  # repeated separator = thousands grouping
        cleaned = cleaned.replace(",", "").replace(".", "")
    else:
        cleaned = cleaned.replace(",", ".")
    if not re.fullmatch(r"-?\d+(\.\d+)?", cleaned):
        raise ValueError("not a number")
    return float(cleaned)


def parse_days(text: str) -> int:
    # Validate the raw text first: folding would silently turn "-3" into 3 and "1,5" into 15.
    match = re.fullmatch(r"\s*(\d+)\s*([^\W\d_]*)\s*", text)
    if not match:
        raise ValueError("not a duration")
    amount, unit = int(match.group(1)), fold(match.group(2)).replace(" ", "")
    factors = {"": 1, "g": 1, "gun": 1, "day": 1, "days": 1, "hafta": 7, "hf": 7, "ay": 30}
    if unit not in factors:
        raise ValueError("unknown duration unit")
    return amount * factors[unit]


def parse_flag(text: str) -> bool | None:
    token = fold(text)
    if token in _TRUE_TOKENS:
        return True
    if token in _FALSE_TOKENS:
        return False
    return None  # not a yes/no token


def split_icd_codes(text: str) -> list[str]:
    codes = (part.strip().strip(".").upper() for part in re.split(r"[;,|/\s]+", text))
    return list(dict.fromkeys(code for code in codes if code))


def decode_export(content: bytes) -> str:
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            return content.decode("cp1254")  # typical Windows-Turkish export encoding
        except UnicodeDecodeError:
            raise ValueError("Unsupported text encoding") from None


# ----------------------------------------------------------------------- reader
class ExportPrescriptionReader:
    """Parses export files into core ``Prescription`` models (implements PrescriptionParserPort)."""

    def __init__(self, column_map: Mapping[str, Sequence[str]] | None = None):
        unknown = set(column_map or {}) - set(DEFAULT_COLUMN_ALIASES)
        if unknown:
            raise ValueError(f"Unknown fields in column_map: {sorted(unknown)}")
        self._aliases: dict[str, set[str]] = {
            field: {fold(a) for a in (*aliases, *(column_map or {}).get(field, ()))}
            for field, aliases in DEFAULT_COLUMN_ALIASES.items()
        }

    def read(self, path: str | Path) -> list[Prescription]:
        return self.parse(Path(path).read_bytes())

    def parse(self, content: bytes) -> list[Prescription]:
        text = decode_export(content)
        lines = text.splitlines()
        header_line = next((line for line in lines if line.strip()), None)
        if header_line is None:
            raise ValueError("Export file is empty")
        delimiter = max(_DELIMITERS, key=lambda d: (header_line.count(d), d == ";"))
        try:
            rows = list(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter))
        except csv.Error:
            raise ValueError("Invalid export file structure") from None
        header_index = next(i for i, row in enumerate(rows) if any(cell.strip() for cell in row))
        columns = self._map_columns(rows[header_index])

        grouped: dict[str, dict] = {}
        for line_number, row in enumerate(rows[header_index + 1 :], start=header_index + 2):
            if not any(cell.strip() for cell in row):
                continue  # blank line
            self._add_row(grouped, columns, row, line_number)
        if not grouped:
            raise ValueError("Export file contains no prescriptions")
        return [self._build(record) for record in grouped.values()]

    # -- column mapping
    def _map_columns(self, header: list[str]) -> dict[str, int]:
        columns: dict[str, int] = {}
        for index, name in enumerate(header):
            folded = fold(name)
            for field, aliases in self._aliases.items():
                if folded in aliases and field not in columns:
                    columns[field] = index
                    break
        missing = [f for f in _REQUIRED if f not in columns]
        if "item_code" not in columns and "item_name" not in columns:
            missing.append("item_code|item_name")
        if missing:
            raise ValueError(f"Export file is missing required columns: {', '.join(missing)}")
        return columns

    # -- row handling
    def _add_row(self, grouped: dict, columns: dict[str, int], row: list[str], line: int) -> None:
        def cell(field: str) -> str:
            index = columns.get(field)
            return row[index].strip() if index is not None and index < len(row) else ""

        def convert(field: str, parser):
            value = cell(field)
            if not value:
                return None
            try:
                return parser(value)
            except ValueError:
                raise ValueError(f"Row {line}: invalid value in field '{field}'") from None

        prescription_id = cell("prescription_id")
        if not prescription_id:
            raise ValueError(f"Row {line}: missing prescription_id")
        record = grouped.setdefault(
            prescription_id,
            {"prescription_id": prescription_id, "patient_id": "", "prescribed_at": None,
             "diagnosis_codes": [], "report_code": None, "has_report": False, "items": []},
        )
        self._merge_scalar(record, "patient_id", cell("patient_id") or None, line)
        self._merge_scalar(record, "prescribed_at", convert("prescribed_at", parse_date), line)
        for code in convert("diagnosis_codes", split_icd_codes) or []:
            if code not in record["diagnosis_codes"]:
                record["diagnosis_codes"].append(code)
        self._merge_report(record, cell("report_code"), line)

        dosage = cell("dosage") or None
        daily_dose = convert("daily_dose", parse_number)
        if daily_dose is None and dosage:
            dose = _DOSE_RE.match(dosage)
            if dose:  # "1x2" -> 2 units per day
                daily_dose = parse_number(dose.group(1)) * parse_number(dose.group(2))
        item_code = cell("item_code") or None
        quantity = convert("quantity", parse_number)
        record["items"].append(
            PrescriptionItem(
                item_code=item_code,
                item_name=cell("item_name") or item_code or "",
                quantity=0.0 if quantity is None else quantity,  # blank -> flagged by positive-quantity rule
                dosage=dosage,
                daily_dose=daily_dose,
                usage_days=convert("usage_days", parse_days),
            )
        )

    @staticmethod
    def _merge_scalar(record: dict, key: str, value, line: int) -> None:
        if value in (None, ""):
            return
        if record[key] in (None, ""):
            record[key] = value
        elif record[key] != value:
            raise ValueError(f"Row {line}: conflicting values for '{key}' within one prescription")

    @staticmethod
    def _merge_report(record: dict, value: str, line: int) -> None:
        if not value:
            return
        flag = parse_flag(value)
        if flag is not None:  # "Evet"/"Hayır" style column
            record["has_report"] = record["has_report"] or flag
        elif record["report_code"] in (None, value):
            record["report_code"] = value
        else:
            raise ValueError(f"Row {line}: conflicting values for 'report_code' within one prescription")

    @staticmethod
    def _build(record: dict) -> Prescription:
        if record["prescribed_at"] is None:
            raise ValueError("A prescription has no date")
        return Prescription(
            prescription_id=record["prescription_id"],
            patient_id=record["patient_id"],
            prescribed_at=record["prescribed_at"],
            items=tuple(record["items"]),
            diagnosis_codes=tuple(record["diagnosis_codes"]),
            report_code=record["report_code"],
            has_report=record["has_report"],
        )
