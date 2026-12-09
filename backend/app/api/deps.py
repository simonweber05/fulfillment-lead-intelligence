from fastapi import Depends
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.domain_registry.service import DomainRegistryService


def get_domain_registry_service(
    db: Session = Depends(get_db),
) -> DomainRegistryService:
    return DomainRegistryService(db)