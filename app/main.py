from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import router
from app.api.ui_routes import UI_DIR, ui_router
from app.core.errors import AuditStorageError, SutServiceError

app = FastAPI(title="E-Recete Audit API", version="0.1.0")
app.include_router(router)
app.include_router(ui_router)
app.mount("/ui/assets", StaticFiles(directory=UI_DIR, html=False), name="ui-assets")


@app.exception_handler(SutServiceError)
async def sut_service_error_handler(request: Request, exc: SutServiceError) -> JSONResponse:
    # Generic body on purpose: no remote payloads, URLs or prescription data.
    return JSONResponse(
        status_code=503, content={"detail": "SUT service is unavailable; audit could not be completed"}
    )


@app.exception_handler(AuditStorageError)
async def audit_storage_error_handler(request: Request, exc: AuditStorageError) -> JSONResponse:
    # Only reached by the history endpoints: saving problems never fail an audit itself.
    return JSONResponse(status_code=503, content={"detail": "Audit history is unavailable"})
