from pathlib import PurePath
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, UploadFile

from app.api.dependencies import (
    get_audit_history_use_case,
    get_audit_use_case,
    get_batch_audit_use_case,
    get_upload_audit_use_case,
)
from app.api.schemas import (
    AuditDetailResponse,
    AuditListResponse,
    AuditReportResponse,
    AuditSessionSummaryResponse,
    BatchAuditResponse,
    BatchPrescriptionRequest,
    PrescriptionRequest,
    UploadSummaryResponse,
)
from app.application.use_cases import (
    AuditHistoryUseCase,
    AuditNotFoundError,
    AuditPrescriptionUseCase,
    BatchAuditUseCase,
    InvalidPrescriptionFileError,
    UploadAuditUseCase,
)
from app.infrastructure.export_reader import ExportPrescriptionReader
from app.infrastructure.readers import CsvPrescriptionReader, JsonPrescriptionReader

router = APIRouter()

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
# upload format -> accepted extensions -> parser (both satisfy PrescriptionParserPort)
_PARSERS = {
    "standard": {".json": JsonPrescriptionReader, ".csv": CsvPrescriptionReader},
    "export": {".csv": ExportPrescriptionReader, ".txt": ExportPrescriptionReader, ".tsv": ExportPrescriptionReader},
}


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@router.post("/v1/prescriptions/check", response_model=AuditReportResponse)
def check_prescription(
    request: PrescriptionRequest,
    response: Response,
    use_case: AuditPrescriptionUseCase = Depends(get_audit_use_case),
) -> AuditReportResponse:
    report = use_case.execute(request.to_domain())
    audit_id = getattr(use_case, "last_audit_id", None)
    if audit_id:
        response.headers["X-Audit-Id"] = audit_id  # saved history session
    return AuditReportResponse.from_domain(report)


@router.post("/v1/prescriptions/batch-check", response_model=BatchAuditResponse)
def batch_check_prescriptions(
    request: BatchPrescriptionRequest,
    use_case: BatchAuditUseCase = Depends(get_batch_audit_use_case),
) -> BatchAuditResponse:
    reports = use_case.execute([prescription.to_domain() for prescription in request.prescriptions])
    return BatchAuditResponse(
        results=[AuditReportResponse.from_domain(report) for report in reports],
        audit_id=getattr(use_case, "last_audit_id", None),
    )


@router.post("/v1/prescriptions/upload", response_model=UploadSummaryResponse)
async def upload_prescriptions(
    file: UploadFile,
    file_format: Annotated[Literal["standard", "export"], Query(alias="format")] = "standard",
    use_case: UploadAuditUseCase = Depends(get_upload_audit_use_case),
) -> UploadSummaryResponse:
    extension = PurePath(file.filename or "").suffix.lower()
    accepted = _PARSERS[file_format]
    parser_class = accepted.get(extension)
    if parser_class is None:
        allowed = " or ".join(accepted)
        raise HTTPException(
            status_code=400, detail=f"Unsupported file type for '{file_format}' format; use {allowed}"
        )
    content = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="File is too large")
    try:
        summary = use_case.execute(content, parser_class(), file_format)
    except InvalidPrescriptionFileError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    return UploadSummaryResponse.from_domain(summary)


@router.get("/v1/audits", response_model=AuditListResponse)
def list_audits(
    limit: Annotated[int, Query(ge=1, le=AuditHistoryUseCase.MAX_LIMIT)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    use_case: AuditHistoryUseCase = Depends(get_audit_history_use_case),
) -> AuditListResponse:
    sessions = use_case.list_sessions(limit=limit, offset=offset)
    return AuditListResponse(
        audits=[AuditSessionSummaryResponse.from_domain(s) for s in sessions],
        limit=limit,
        offset=offset,
    )


@router.get("/v1/audits/{audit_id}", response_model=AuditDetailResponse)
def get_audit(
    audit_id: str,
    use_case: AuditHistoryUseCase = Depends(get_audit_history_use_case),
) -> AuditDetailResponse:
    try:
        detail = use_case.get_session(audit_id)
    except AuditNotFoundError:
        raise HTTPException(status_code=404, detail="Audit not found") from None
    return AuditDetailResponse.from_detail(detail)
