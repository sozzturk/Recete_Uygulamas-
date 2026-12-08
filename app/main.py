from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.routes import router
from app.core.errors import SutServiceError

app = FastAPI(title="E-Recete Audit API", version="0.1.0")
app.include_router(router)


@app.exception_handler(SutServiceError)
async def sut_service_error_handler(request: Request, exc: SutServiceError) -> JSONResponse:
    # Generic body on purpose: no remote payloads, URLs or prescription data.
    return JSONResponse(
        status_code=503, content={"detail": "SUT service is unavailable; audit could not be completed"}
    )
