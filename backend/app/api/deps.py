from collections.abc import AsyncGenerator

from fastapi import Depends, HTTPException, Request, status
from redis.asyncio import Redis, from_url as redis_from_url
from sqlalchemy.orm import Session

from app.analytics.service import AnalyticsService
from app.auth.auth_service import AuthService
from app.auth.integration_service import (
    IntegrationService,
    get_active_dataforseo_credentials_from_db,
    get_active_hubspot_token_from_db,
)
from app.auth.security import SESSION_COOKIE_NAME
from app.core.config import settings
from app.crawler.safe_client import SafeHttpClient
from app.crawler.service import WebsiteCrawlerService
from app.crm.hubspot import HubSpotCrmAdapter
from app.crm.registry import CrmConnectorRegistry
from app.crm.service import CrmSyncService
from app.db.models.auth_models import User
from app.db.session import get_db
from app.discovery.providers import DataForSEOAdapter
from app.discovery.registry import DiscoveryProviderRegistry
from app.discovery.repository import DiscoveryRepository
from app.discovery.scheduler import DiscoveryService
from app.domain_registry.service import DomainRegistryService
from app.extraction.service import EntityExtractionService
from app.pipeline.service import LeadPipelineService
from app.scoring.icp_profile import IcpProfileService
from app.scoring.revenue import PricingConfigService
from app.scoring.service import LeadScoringService
from app.workers.queue import RedisJobQueue


def get_auth_service(db: Session = Depends(get_db)) -> AuthService:
    return AuthService(db)


def get_integration_service(db: Session = Depends(get_db)) -> IntegrationService:
    return IntegrationService(db)


def get_optional_current_user(
    request: Request,
    service: AuthService = Depends(get_auth_service),
) -> User | None:
    raw_token = request.cookies.get(SESSION_COOKIE_NAME)
    return service.get_user_by_session_token(raw_token)


def get_current_user(
    user: User | None = Depends(get_optional_current_user),
) -> User:
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Nicht angemeldet. Bitte zuerst einloggen.",
        )
    return user


def get_analytics_service(db: Session = Depends(get_db)) -> AnalyticsService:
    return AnalyticsService(db)


def get_domain_registry_service(
    db: Session = Depends(get_db),
) -> DomainRegistryService:
    return DomainRegistryService(db)


def get_discovery_repository(
    db: Session = Depends(get_db),
) -> DiscoveryRepository:
    return DiscoveryRepository(db)


def build_discovery_provider_registry(
    db: Session | None = None,
    *,
    user_id: int | None = None,
) -> DiscoveryProviderRegistry:
    db_login: str | None = None
    db_password: str | None = None
    if db is not None:
        db_login, db_password = get_active_dataforseo_credentials_from_db(
            db, user_id=user_id
        )

    registry = DiscoveryProviderRegistry()
    registry.register(
        DataForSEOAdapter(
            login=db_login or settings.dataforseo_login,
            password=db_password or settings.dataforseo_password,
            base_url=settings.dataforseo_base_url,
            timeout_seconds=settings.dataforseo_timeout_seconds,
            max_retries=settings.dataforseo_max_retries,
        )
    )
    return registry


def get_discovery_provider_registry(
    db: Session = Depends(get_db),
    current_user: User | None = Depends(get_optional_current_user),
) -> DiscoveryProviderRegistry:
    return build_discovery_provider_registry(
        db=db,
        user_id=current_user.id if current_user is not None else None,
    )


def get_discovery_service(
    db: Session = Depends(get_db),
    provider_registry: DiscoveryProviderRegistry = Depends(get_discovery_provider_registry),
) -> DiscoveryService:
    return DiscoveryService(db=db, provider_registry=provider_registry)


def get_safe_http_client() -> SafeHttpClient:
    return SafeHttpClient()


def get_website_crawler_service(
    db: Session = Depends(get_db),
    http_client: SafeHttpClient = Depends(get_safe_http_client),
) -> WebsiteCrawlerService:
    return WebsiteCrawlerService(db=db, http_client=http_client)


def get_entity_extraction_service(
    db: Session = Depends(get_db),
) -> EntityExtractionService:
    return EntityExtractionService(db=db)


def get_lead_scoring_service(
    db: Session = Depends(get_db),
) -> LeadScoringService:
    return LeadScoringService(db=db)


def get_icp_profile_service(
    db: Session = Depends(get_db),
) -> IcpProfileService:
    return IcpProfileService(db=db)


def get_pricing_config_service(
    db: Session = Depends(get_db),
) -> PricingConfigService:
    return PricingConfigService(db=db)


def get_lead_pipeline_service(
    db: Session = Depends(get_db),
    http_client: SafeHttpClient = Depends(get_safe_http_client),
) -> LeadPipelineService:
    return LeadPipelineService(db=db, http_client=http_client)


def get_crm_connector_registry(
    db: Session = Depends(get_db),
    current_user: User | None = Depends(get_optional_current_user),
) -> CrmConnectorRegistry:
    registry = CrmConnectorRegistry()
    db_token = get_active_hubspot_token_from_db(
        db,
        user_id=current_user.id if current_user is not None else None,
    )
    registry.register(
        HubSpotCrmAdapter(
            access_token=db_token or settings.hubspot_access_token,
            base_url=settings.hubspot_base_url,
            timeout_seconds=settings.hubspot_timeout_seconds,
        )
    )
    return registry


def get_crm_sync_service(
    db: Session = Depends(get_db),
    connector_registry: CrmConnectorRegistry = Depends(get_crm_connector_registry),
) -> CrmSyncService:
    return CrmSyncService(db=db, connector_registry=connector_registry)


async def get_redis_client() -> AsyncGenerator[Redis, None]:
    client = redis_from_url(settings.redis_url, decode_responses=True)
    try:
        yield client
    finally:
        await client.aclose()


def get_queue_namespace() -> str:
    return "fli"


def get_job_queue(
    redis_client: Redis = Depends(get_redis_client),
    namespace: str = Depends(get_queue_namespace),
) -> RedisJobQueue:
    return RedisJobQueue(redis_client, namespace=namespace)
