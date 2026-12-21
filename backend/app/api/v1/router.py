from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.api.v1.analytics import router as analytics_router
from app.api.v1.auth import router as auth_router
from app.api.v1.crawler import router as crawler_router
from app.api.v1.crm import router as crm_router
from app.api.v1.discovery import router as discovery_router
from app.api.v1.domains import router as domains_router
from app.api.v1.exclusions import router as exclusions_router
from app.api.v1.extraction import router as extraction_router
from app.api.v1.jobs import router as jobs_router
from app.api.v1.pipeline import router as pipeline_router
from app.api.v1.saas import get_saas_auth_service, router as saas_router
from app.api.v1.scoring import router as scoring_router
from app.core.config import settings
from app.saas.auth_service import SAAS_SESSION_COOKIE_NAME, SaasAuthService


def _guard_legacy_routes_in_prod(
    request: Request,
    auth_service: SaasAuthService = Depends(get_saas_auth_service),
) -> None:
    enforce = settings.legacy_api_admin_only or settings.app_env.strip().lower() in {
        "prod",
        "production",
        "staging",
    }
    if not enforce:
        return

    auth_header = (request.headers.get("authorization") or "").strip()
    token: str | None = None
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip() or None
    if not token:
        token = request.cookies.get(SAAS_SESSION_COOKIE_NAME)

    ctx = auth_service.authenticate_token(token)
    if ctx is None or not ctx.is_system_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Legacy-Endpunkte sind im SaaS-Betrieb nur für System-Administratoren freigegeben.",
        )


_legacy_deps = [Depends(_guard_legacy_routes_in_prod)]

api_v1_router = APIRouter(prefix="/api/v1")
api_v1_router.include_router(domains_router, dependencies=_legacy_deps)
api_v1_router.include_router(exclusions_router, dependencies=_legacy_deps)
api_v1_router.include_router(discovery_router, dependencies=_legacy_deps)
api_v1_router.include_router(jobs_router, dependencies=_legacy_deps)
api_v1_router.include_router(crawler_router, dependencies=_legacy_deps)
api_v1_router.include_router(extraction_router, dependencies=_legacy_deps)
api_v1_router.include_router(scoring_router, dependencies=_legacy_deps)
api_v1_router.include_router(pipeline_router, dependencies=_legacy_deps)
api_v1_router.include_router(analytics_router, dependencies=_legacy_deps)
api_v1_router.include_router(auth_router, dependencies=_legacy_deps)
api_v1_router.include_router(crm_router, dependencies=_legacy_deps)
api_v1_router.include_router(saas_router)