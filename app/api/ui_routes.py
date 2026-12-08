from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse, RedirectResponse

UI_DIR = Path(__file__).resolve().parent / "ui"

ui_router = APIRouter(include_in_schema=False)

# Static page only: scripts/styles come from our own origin, nothing is stored client-side.
_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
}


@ui_router.get("/ui")
def pharmacist_ui() -> FileResponse:
    return FileResponse(UI_DIR / "index.html", media_type="text/html", headers=_HEADERS)


@ui_router.get("/")
def root() -> RedirectResponse:
    return RedirectResponse(url="/ui")
