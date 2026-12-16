from fastapi import APIRouter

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
from app.api.v1.saas import router as saas_router
from app.api.v1.scoring import router as scoring_router

api_v1_router = APIRouter(prefix="/api/v1")
api_v1_router.include_router(domains_router)
api_v1_router.include_router(exclusions_router)
api_v1_router.include_router(discovery_router)
api_v1_router.include_router(jobs_router)
api_v1_router.include_router(crawler_router)
api_v1_router.include_router(extraction_router)
api_v1_router.include_router(scoring_router)
api_v1_router.include_router(pipeline_router)
api_v1_router.include_router(analytics_router)
api_v1_router.include_router(auth_router)
api_v1_router.include_router(crm_router)
api_v1_router.include_router(saas_router)