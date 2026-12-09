"""SQLAlchemy engine factory and table definitions (audit history and rule definitions).

Privacy: the schema stores audit *results* and rule definitions only. There are intentionally no columns for patient
identity (national ID, name, phone, patient id), item names or uploaded file names.
"""

from datetime import datetime
from pathlib import Path

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.pool import StaticPool
from sqlalchemy import create_engine

DEFAULT_DATABASE_URL = "sqlite:///./data/audit.db"


class Base(DeclarativeBase):
    pass


class AuditSessionRow(Base):
    __tablename__ = "audit_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    audit_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    source: Mapped[str] = mapped_column(String(16))
    file_format: Mapped[str | None] = mapped_column(String(16), nullable=True)
    total_prescriptions: Mapped[int] = mapped_column(Integer)
    passed_prescriptions: Mapped[int] = mapped_column(Integer)
    error_prescriptions: Mapped[int] = mapped_column(Integer)
    warning_prescriptions: Mapped[int] = mapped_column(Integer)

    prescriptions: Mapped[list["PrescriptionResultRow"]] = relationship(
        back_populates="audit_session",
        cascade="all, delete-orphan",
        order_by="PrescriptionResultRow.position",
    )


class PrescriptionResultRow(Base):
    __tablename__ = "audit_prescription_results"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    audit_session_id: Mapped[int] = mapped_column(
        ForeignKey("audit_sessions.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer)
    prescription_id: Mapped[str] = mapped_column(String(255))
    passed: Mapped[bool] = mapped_column(Boolean)

    audit_session: Mapped[AuditSessionRow] = relationship(back_populates="prescriptions")
    findings: Mapped[list["FindingRow"]] = relationship(
        back_populates="prescription_result",
        cascade="all, delete-orphan",
        order_by="FindingRow.position",
    )


class FindingRow(Base):
    __tablename__ = "audit_findings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    prescription_result_id: Mapped[int] = mapped_column(
        ForeignKey("audit_prescription_results.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer)
    rule_id: Mapped[str] = mapped_column(String(128))
    severity: Mapped[str] = mapped_column(String(16))
    source: Mapped[str] = mapped_column(String(32))  # "local" / "sut_service"
    message: Mapped[str] = mapped_column(Text)
    field: Mapped[str] = mapped_column(String(128))
    item_code: Mapped[str | None] = mapped_column(String(255), nullable=True)

    prescription_result: Mapped[PrescriptionResultRow] = relationship(back_populates="findings")


class RuleRow(Base):
    """A local rule definition. Only local rules are stored (source is implicitly "local")."""

    __tablename__ = "rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    rule_id: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    position: Mapped[int] = mapped_column(Integer, index=True)  # evaluation order
    description: Mapped[str] = mapped_column(Text)
    target: Mapped[str] = mapped_column(String(16))
    field: Mapped[str] = mapped_column(String(128))
    operator: Mapped[str] = mapped_column(String(32))
    expected = mapped_column(JSON)  # any JSON value (number, bool, string, list, null)
    severity: Mapped[str] = mapped_column(String(16))
    message: Mapped[str] = mapped_column(Text)
    item_codes = mapped_column(JSON, nullable=True)  # list of item codes the rule is scoped to
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


def create_db_engine(url: str) -> Engine:
    """Create an engine for SQLite (file or in-memory) or any SQLAlchemy URL such as PostgreSQL.

    The URL is never echoed in errors (it may contain credentials).
    """
    try:
        parsed = make_url(url)
    except ArgumentError:
        raise ValueError("DATABASE_URL is not a valid database URL") from None
    if parsed.get_backend_name() == "sqlite":
        options: dict = {"connect_args": {"check_same_thread": False}}
        if parsed.database in (None, "", ":memory:"):
            options["poolclass"] = StaticPool  # one shared connection keeps the memory DB alive
        else:
            Path(parsed.database).parent.mkdir(parents=True, exist_ok=True)
        return create_engine(url, **options)
    return create_engine(url, pool_pre_ping=True)
