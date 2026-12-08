import json
from pathlib import Path
from typing import Any

from app.core.models import RuleDefinition


class JsonFileRuleProvider:
    def __init__(self, path: str | Path):
        self._path = Path(path)

    def get_rules(self) -> list[RuleDefinition]:
        with self._path.open(encoding="utf-8") as file:
            payload: Any = json.load(file)
        if not isinstance(payload, list):
            raise ValueError("Rule file must contain a JSON array")
        try:
            return [RuleDefinition(**rule) for rule in payload]
        except (TypeError, ValueError) as exc:
            raise ValueError("Rule file contains an invalid rule definition") from exc


class MockRuleProvider:
    def get_rules(self) -> list[RuleDefinition]:
        return [
            RuleDefinition(
                rule_id="positive-quantity",
                description="Prescription item quantity must be positive.",
                target="item",
                field="quantity",
                operator="gt",
                expected=0,
                severity="error",
                message="Kalem miktarı sıfırdan büyük olmalıdır.",
            )
        ]
