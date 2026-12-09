import logging
import uuid
from collections.abc import Sequence
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import selectinload, sessionmaker

from app.core.errors import AuditStorageError
from app.core.models import (
    AUDIT_SOURCES,
    AuditCounts,
    AuditFinding,
    AuditReport,
    AuditSessionDetail,
    AuditSessionSummary,
)
from app.infrastructure.database import (
    AuditSessionRow,
    Base,
    FindingRow,
    PrescriptionResultRow,
)

logger = logging.getLogger(__name__)
_ID_LIMIT = 255


def _clip(value: str | None, limit: int) -> str | None:
    return value if value is None or len(value) <= limit else value[:limit]


def _as_utc(moment: datetime) -> datetime:
    return moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment.astimezone(timezone.utc)


def _summary(row: AuditSessionRow) -> AuditSessionSummary:
    return AuditSessionSummary(
        audit_id=row.audit_id,
        created_at=_as_utc(row.created_at),
        source=row.source,
        file_format=row.file_format,
        counts=AuditCounts(
            total_prescriptions=row.total_prescriptions,
            passed_prescriptions=row.passed_prescriptions,
            error_prescriptions=row.error_prescriptions,
            warning_prescriptions=row.warning_prescriptions,
        ),
    )


class SqlAlchemyAuditRepository:
    """AuditRepositoryPort implementation (SQLite by default, PostgreSQL-compatible schema)."""

    def __init__(self, engine: Engine):
        self._sessions = sessionmaker(engine, expire_on_commit=False)
        try:
            Base.metadata.create_all(engine)
        except SQLAlchemyError as exc:
            raise self._storage_error("initialize", exc) from None

    def save(
        self, source: str, file_format: str | None, reports: Sequence[AuditReport]
    ) -> AuditSessionSummary:
        if source not in AUDIT_SOURCES:
            raise ValueError(f"Unsupported audit source: {source}")
        counts = AuditCounts.from_reports(reports)
        row = AuditSessionRow(
            audit_id=uuid.uuid4().hex,
            created_at=datetime.now(timezone.utc),
            source=source,
            file_format=file_format,
            total_prescriptions=counts.total_prescriptions,
            passed_prescriptions=counts.passed_prescriptions,
            error_prescriptions=counts.error_prescriptions,
            warning_prescriptions=counts.warning_prescriptions,
        )
        for position, report in enumerate(reports):
            result = PrescriptionResultRow(
                position=position,
                prescription_id=_clip(report.prescription_id, _ID_LIMIT),
                passed=report.passed,
            )
            result.findings = [
                FindingRow(
                    position=index,
                    rule_id=_clip(f.rule_id, 128),
                    severity=_clip(f.severity, 16),
                    source=_clip(f.source, 32),
                    message=f.message,
                    field=_clip(f.field, 128),
                    item_code=_clip(f.item_code, _ID_LIMIT),
                )
                for index, f in enumerate(report.findings)
            ]
            row.prescriptions.append(result)
        try:
            with self._sessions.begin() as session:
                session.add(row)
            return _summary(row)
        except SQLAlchemyError as exc:
            raise self._storage_error("save", exc) from None

    def list_sessions(self, limit: int = 50, offset: int = 0) -> list[AuditSessionSummary]:
        statement = select(AuditSessionRow).order_by(AuditSessionRow.id.desc()).limit(limit).offset(offset)
        try:
            with self._sessions() as session:
                return [_summary(row) for row in session.scalars(statement)]
        except SQLAlchemyError as exc:
            raise self._storage_error("list", exc) from None

    def get_session(self, audit_id: str) -> AuditSessionDetail | None:
        statement = (
            select(AuditSessionRow)
            .where(AuditSessionRow.audit_id == audit_id)
            .options(selectinload(AuditSessionRow.prescriptions).selectinload(PrescriptionResultRow.findings))
        )
        try:
            with self._sessions() as session:
                row = session.scalars(statement).first()
                if row is None:
                    return None
                reports = tuple(
                    AuditReport(
                        prescription_id=result.prescription_id,
                        findings=tuple(
                            AuditFinding(
                                rule_id=f.rule_id,
                                severity=f.severity,
                                message=f.message,
                                field=f.field,
                                item_code=f.item_code,
                                source=f.source,
                            )
                            for f in result.findings
                        ),
                    )
                    for result in row.prescriptions
                )
                return AuditSessionDetail(summary=_summary(row), reports=reports)
        except SQLAlchemyError as exc:
            raise self._storage_error("get", exc) from None

    @staticmethod
    def _storage_error(action: str, exc: Exception) -> AuditStorageError:
        # Only the exception class is logged: driver messages may echo SQL parameters.
        logger.warning("Audit store %s failed: %s", action, type(exc).__name__)
        return AuditStorageError(f"Audit history store failed to {action}")
