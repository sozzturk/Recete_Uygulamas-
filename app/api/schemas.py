from datetime import date, datetime

from pydantic import BaseModel, Field

from app.application.use_cases import BatchAuditSummary
from app.core.models import AuditSessionDetail, AuditSessionSummary, AuditReport, Prescription, PrescriptionItem


class PrescriptionItemRequest(BaseModel):
    item_code: str | None = None
    item_name: str = Field(min_length=1)
    quantity: float
    dosage: str | None = None
    daily_dose: float | None = Field(default=None, ge=0)
    usage_days: int | None = Field(default=None, ge=0)


class PrescriptionRequest(BaseModel):
    prescription_id: str = Field(min_length=1)
    patient_id: str = Field(min_length=1)
    prescribed_at: date
    items: list[PrescriptionItemRequest]
    diagnosis_codes: list[str] = Field(default_factory=list)
    report_code: str | None = None
    has_report: bool = False

    def to_domain(self) -> Prescription:
        return Prescription(
            prescription_id=self.prescription_id,
            patient_id=self.patient_id,
            prescribed_at=self.prescribed_at,
            items=tuple(
                PrescriptionItem(
                    item_code=item.item_code,
                    item_name=item.item_name,
                    quantity=item.quantity,
                    dosage=item.dosage,
                    daily_dose=item.daily_dose,
                    usage_days=item.usage_days,
                )
                for item in self.items
            ),
            diagnosis_codes=tuple(self.diagnosis_codes),
            report_code=self.report_code,
            has_report=self.has_report,
        )


class AuditFindingResponse(BaseModel):
    rule_id: str
    severity: str
    message: str
    field: str
    item_code: str | None
    source: str = "local"  # "local" or "sut_service"


class AuditReportResponse(BaseModel):
    prescription_id: str
    passed: bool
    findings: list[AuditFindingResponse]

    @classmethod
    def from_domain(cls, report: AuditReport) -> "AuditReportResponse":
        return cls(
            prescription_id=report.prescription_id,
            passed=report.passed,
            findings=[
                AuditFindingResponse(
                    rule_id=finding.rule_id,
                    severity=finding.severity,
                    message=finding.message,
                    field=finding.field,
                    item_code=finding.item_code,
                    source=finding.source,
                )
                for finding in report.findings
            ],
        )


class BatchPrescriptionRequest(BaseModel):
    prescriptions: list[PrescriptionRequest] = Field(min_length=1)


class BatchAuditResponse(BaseModel):
    results: list[AuditReportResponse]
    audit_id: str | None = None  # saved history session, if any


class PrescriptionSummaryResponse(BaseModel):
    prescription_id: str
    passed: bool
    findings: list[AuditFindingResponse]


class UploadSummaryResponse(BaseModel):
    total_prescriptions: int
    passed_prescriptions: int
    error_prescriptions: int
    warning_prescriptions: int
    prescriptions: list[PrescriptionSummaryResponse]
    audit_id: str | None = None  # saved history session, if any

    @classmethod
    def from_domain(cls, summary: BatchAuditSummary) -> "UploadSummaryResponse":
        return cls(
            total_prescriptions=summary.total_prescriptions,
            passed_prescriptions=summary.passed_prescriptions,
            error_prescriptions=summary.error_prescriptions,
            warning_prescriptions=summary.warning_prescriptions,
            audit_id=summary.audit_id,
            prescriptions=[
                PrescriptionSummaryResponse(
                    prescription_id=item.prescription_id,
                    passed=item.passed,
                    findings=AuditReportResponse.from_domain(
                        AuditReport(item.prescription_id, item.findings)
                    ).findings,
                )
                for item in summary.prescriptions
            ],
        )


class AuditSessionSummaryResponse(BaseModel):
    audit_id: str
    created_at: datetime
    source: str  # "single" | "batch" | "upload"
    file_format: str | None
    total_prescriptions: int
    passed_prescriptions: int
    error_prescriptions: int
    warning_prescriptions: int

    @classmethod
    def from_domain(cls, summary: AuditSessionSummary) -> "AuditSessionSummaryResponse":
        return cls(
            audit_id=summary.audit_id,
            created_at=summary.created_at,
            source=summary.source,
            file_format=summary.file_format,
            total_prescriptions=summary.counts.total_prescriptions,
            passed_prescriptions=summary.counts.passed_prescriptions,
            error_prescriptions=summary.counts.error_prescriptions,
            warning_prescriptions=summary.counts.warning_prescriptions,
        )


class AuditListResponse(BaseModel):
    audits: list[AuditSessionSummaryResponse]
    limit: int
    offset: int


class AuditDetailResponse(AuditSessionSummaryResponse):
    """Same shape as UploadSummaryResponse plus the session metadata."""

    prescriptions: list[PrescriptionSummaryResponse]

    @classmethod
    def from_detail(cls, detail: AuditSessionDetail) -> "AuditDetailResponse":
        base = AuditSessionSummaryResponse.from_domain(detail.summary)
        return cls(
            **base.model_dump(),
            prescriptions=[
                PrescriptionSummaryResponse(
                    prescription_id=report.prescription_id,
                    passed=report.passed,
                    findings=AuditReportResponse.from_domain(report).findings,
                )
                for report in detail.reports
            ],
        )
