from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

router = APIRouter(tags=["web"])

DASHBOARD_HTML_PATH = Path(__file__).resolve().parent / "dashboard.html"


@router.get("/dashboard", response_class=HTMLResponse, include_in_schema=False)
def render_dashboard() -> HTMLResponse:
    content = DASHBOARD_HTML_PATH.read_text(encoding="utf-8")
    return HTMLResponse(
        content=content,
        media_type="text/html; charset=utf-8",
        headers={"Cache-Control": "no-store, max-age=0"},
    )
