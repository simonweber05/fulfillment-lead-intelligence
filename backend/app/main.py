from collections.abc import Awaitable, Callable
import logging
from urllib.parse import urlsplit
import uuid

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.health import router as health_router
from app.api.v1.router import api_v1_router
from app.auth.security import SESSION_COOKIE_NAME
from app.core.config import settings
from app.core.logging import configure_logging, request_id_ctx
from app.saas.auth_service import SAAS_SESSION_COOKIE_NAME
from app.web.router import STATIC_DIR, router as web_router

configure_logging(settings.log_level)
logger = logging.getLogger("fli.api")

_CSRF_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_AUTH_COOKIES = frozenset({SESSION_COOKIE_NAME, SAAS_SESSION_COOKIE_NAME})


def _is_cross_origin_cookie_request(request: Request) -> bool:
    if request.method not in _CSRF_METHODS:
        return False
    if not any(cookie_name in request.cookies for cookie_name in _AUTH_COOKIES):
        return False
    origin = (request.headers.get("origin") or "").strip()
    if not origin:
        return False
    origin_host = urlsplit(origin).netloc.strip().lower()
    expected_host = (request.headers.get("host") or request.url.netloc).strip().lower()
    return bool(origin_host and expected_host and origin_host != expected_host)


def create_app() -> FastAPI:
    application = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
    )

    @application.middleware("http")
    async def request_context_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        req_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        token = request_id_ctx.set(req_id)
        try:
            if _is_cross_origin_cookie_request(request):
                response: Response = JSONResponse(
                    status_code=403,
                    content={"detail": "Cross-Origin-Anfrage blockiert (CSRF-Schutz)."},
                )
            else:
                response = await call_next(request)

            response.headers["X-Request-ID"] = req_id
            response.headers.setdefault("X-Content-Type-Options", "nosniff")
            response.headers.setdefault("X-Frame-Options", "DENY")
            response.headers.setdefault(
                "Referrer-Policy", "strict-origin-when-cross-origin"
            )
            response.headers.setdefault(
                "Permissions-Policy", "camera=(), microphone=(), geolocation=()"
            )
            if request.url.path.startswith(
                ("/api/v1/auth", "/api/v1/integrations", "/api/v1/saas")
            ):
                response.headers["Cache-Control"] = "no-store"

            logger.info("%s %s -> %s", request.method, request.url.path, response.status_code)
            return response
        finally:
            request_id_ctx.reset(token)

    application.mount(
        "/dashboard/static",
        StaticFiles(directory=str(STATIC_DIR)),
        name="dashboard-static",
    )
    application.include_router(health_router)
    application.include_router(api_v1_router)
    application.include_router(web_router)
    return application


app = create_app()
