from fastapi import Depends
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import get_db
from app.discovery.providers import DataForSEOAdapter
from app.discovery.registry import DiscoveryProviderRegistry
from app.discovery.scheduler import DiscoveryService
from app.domain_registry.service import DomainRegistryService


def get_domain_registry_service(
    db: Session = Depends(get_db),
) -> DomainRegistryService:
    return DomainRegistryService(db)


def get_discovery_provider_registry() -> DiscoveryProviderRegistry:
    registry = DiscoveryProviderRegistry()
    registry.register(
        DataForSEOAdapter(
            login=settings.dataforseo_login,
            password=settings.dataforseo_password,
            base_url=settings.dataforseo_base_url,
            timeout_seconds=settings.dataforseo_timeout_seconds,
            max_retries=settings.dataforseo_max_retries,
        )
    )
    return registry


def get_discovery_service(
    db: Session = Depends(get_db),
    provider_registry: DiscoveryProviderRegistry = Depends(get_discovery_provider_registry),
) -> DiscoveryService:
    return DiscoveryService(db=db, provider_registry=provider_registry)