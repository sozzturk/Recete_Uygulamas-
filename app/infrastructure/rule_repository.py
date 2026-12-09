import logging
from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.errors import RuleStorageError
from app.core.models import SOURCE_LOCAL, RuleDefinition
from app.core.rule_engine import RuleEngine
from app.infrastructure.database import Base, RuleRow

logger = logging.getLogger(__name__)


def _to_rule(row: RuleRow) -> RuleDefinition:
    return RuleDefinition(
        rule_id=row.rule_id,
        description=row.description,
        target=row.target,
        field=row.field,
        operator=row.operator,
        expected=row.expected,
        severity=row.severity,
        message=row.message,
        source=SOURCE_LOCAL,
        item_codes=tuple(row.item_codes) if row.item_codes is not None else None,
        enabled=bool(row.enabled),
    )


def _apply(row: RuleRow, rule: RuleDefinition) -> None:
    row.description = rule.description
    row.target = rule.target
    row.field = rule.field
    row.operator = rule.operator
    row.expected = rule.expected
    row.severity = rule.severity
    row.message = rule.message
    row.item_codes = list(rule.item_codes) if rule.item_codes is not None else None
    row.enabled = rule.enabled


def _validate(rule: RuleDefinition) -> None:
    if rule.source != SOURCE_LOCAL:
        raise ValueError("Only local rules can be stored; SUT service rules come from the service")
    if not isinstance(rule.rule_id, str) or not rule.rule_id.strip() or len(rule.rule_id) > 128:
        raise ValueError("rule_id must be a non-empty string of at most 128 characters")
    RuleEngine.validate_rule(rule)


class SqlAlchemyRuleRepository:
    """RuleRepositoryPort implementation (also usable as a RuleProviderPort)."""

    def __init__(self, engine: Engine):
        self._sessions = sessionmaker(engine, expire_on_commit=False)
        try:
            Base.metadata.create_all(engine)
        except SQLAlchemyError as exc:
            raise self._storage_error("initialize", exc) from None

    # -- RuleProviderPort
    def get_rules(self) -> list[RuleDefinition]:
        return self._read(select(RuleRow).where(RuleRow.enabled.is_(True)).order_by(RuleRow.position, RuleRow.id))

    # -- management
    def list_rules(self) -> list[RuleDefinition]:
        return self._read(select(RuleRow).order_by(RuleRow.position, RuleRow.id))

    def get_rule(self, rule_id: str) -> RuleDefinition | None:
        found = self._read(select(RuleRow).where(RuleRow.rule_id == rule_id))
        return found[0] if found else None

    def upsert_rule(self, rule: RuleDefinition) -> None:
        _validate(rule)
        try:
            with self._sessions.begin() as session:
                row = session.scalars(select(RuleRow).where(RuleRow.rule_id == rule.rule_id)).first()
                if row is None:
                    row = RuleRow(rule_id=rule.rule_id, position=self._next_position(session))
                    session.add(row)
                _apply(row, rule)
        except SQLAlchemyError as exc:
            raise self._storage_error("save a rule", exc) from None

    def set_enabled(self, rule_id: str, enabled: bool) -> bool:
        try:
            with self._sessions.begin() as session:
                row = session.scalars(select(RuleRow).where(RuleRow.rule_id == rule_id)).first()
                if row is None:
                    return False
                row.enabled = enabled
                return True
        except SQLAlchemyError as exc:
            raise self._storage_error("update a rule", exc) from None

    def delete_rule(self, rule_id: str) -> bool:
        try:
            with self._sessions.begin() as session:
                row = session.scalars(select(RuleRow).where(RuleRow.rule_id == rule_id)).first()
                if row is None:
                    return False
                session.delete(row)
                return True
        except SQLAlchemyError as exc:
            raise self._storage_error("delete a rule", exc) from None

    def seed_missing(self, rules: Sequence[RuleDefinition]) -> int:
        """Insert-only and idempotent: stored rules (including edited or disabled ones) win."""
        rules = list(rules)
        for rule in rules:
            _validate(rule)
        if len({rule.rule_id for rule in rules}) != len(rules):
            raise ValueError("Duplicate rule_id in the rules to seed")
        for attempt in (1, 2):  # a second process may seed at the same time: retry once on conflict
            try:
                with self._sessions.begin() as session:
                    existing = set(session.scalars(select(RuleRow.rule_id)))
                    position = self._next_position(session)
                    inserted = 0
                    for rule in rules:
                        if rule.rule_id in existing:
                            continue
                        row = RuleRow(rule_id=rule.rule_id, position=position + inserted)
                        _apply(row, rule)
                        session.add(row)
                        inserted += 1
                return inserted
            except IntegrityError as exc:
                if attempt == 2:
                    raise self._storage_error("seed rules", exc) from None
            except SQLAlchemyError as exc:
                raise self._storage_error("seed rules", exc) from None
        return 0  # pragma: no cover

    # -- helpers
    def _read(self, statement) -> list[RuleDefinition]:
        try:
            with self._sessions() as session:
                return [_to_rule(row) for row in session.scalars(statement)]
        except SQLAlchemyError as exc:
            raise self._storage_error("read rules", exc) from None

    @staticmethod
    def _next_position(session: Session) -> int:
        return (session.scalar(select(func.max(RuleRow.position))) or 0) + 1

    @staticmethod
    def _storage_error(action: str, exc: Exception) -> RuleStorageError:
        # Only the exception class is logged: driver messages may echo SQL parameters.
        logger.warning("Rule store failed to %s: %s", action, type(exc).__name__)
        return RuleStorageError(f"Rule store failed to {action}")
