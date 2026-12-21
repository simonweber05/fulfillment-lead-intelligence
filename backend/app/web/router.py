from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import HTMLResponse, RedirectResponse

router = APIRouter(tags=["web"])

WEB_DIR = Path(__file__).resolve().parent
TEMPLATE_HTML_PATH = WEB_DIR / "templates" / "dashboard.html"
STATIC_DIR = WEB_DIR / "static"
CSS_DIR = STATIC_DIR / "css"
JS_DIR = STATIC_DIR / "js"


def build_dashboard_html() -> str:
    template = TEMPLATE_HTML_PATH.read_text(encoding="utf-8")
    css_bundle = "\n\n".join(
        path.read_text(encoding="utf-8") for path in sorted(CSS_DIR.glob("*.css"))
    )
    js_bundle = "\n\n".join(
        path.read_text(encoding="utf-8") for path in sorted(JS_DIR.glob("*.js"))
    )
    return template.replace("/* __FLI_STYLES__ */", css_bundle).replace(
        "/* __FLI_SCRIPTS__ */", js_bundle
    )


@router.get("/", include_in_schema=False)
def redirect_root_to_dashboard() -> RedirectResponse:
    return RedirectResponse(url="/dashboard", status_code=302)


@router.get("/dashboard", response_class=HTMLResponse, include_in_schema=False)
def render_dashboard() -> HTMLResponse:
    return HTMLResponse(
        content=build_dashboard_html(),
        media_type="text/html; charset=utf-8",
        headers={"Cache-Control": "no-store, max-age=0"},
    )
