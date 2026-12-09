from datetime import datetime, timezone
import uuid

from sqlalchemy.orm import Session

from app.domain_registry.normalizer import normalize_url
from app.domain_registry.repository import DomainRegistryRepository
from app.domain_registry.schemas import (
    DomainDetailRead,
    DomainIngestRequest,
    DomainIngestResponse,
    DomainListResponse,
    DomainRead,
    ExclusionCreateRequest,
    ExclusionRead,
    ExclusionRevokeRequest,
    WebEntityRead,
)


class DomainRegistryService:
    def __init__(self, db: Session) -> None:
        self._db = db
        self._repo = DomainRegistryRepository(db)

    def ingest_url(self, payload: DomainIngestRequest) -> DomainIngestResponse:
        # 1. URL deterministisch normalisieren & validieren (wirft ValueError bei ungültigen URLs)
        norm = normalize_url(payload.url)
        seen_at = datetime.now(timezone.utc)

        try:
            provider_id = self._repo.get_active_provider_id(payload.source)

            upserted = self._repo.upsert_domain_and_entity(norm=norm, seen_at=seen_at)
            url_id = self._repo.upsert_domain_url(
                domain_id=upserted.domain_id,
                web_entity_id=upserted.web_entity_id,
                raw_url=payload.url,
                norm=norm,
                seen_at=seen_at,
            )
            self._repo.insert_discovery_event(
                domain_id=upserted.domain_id,
                web_entity_id=upserted.web_entity_id,
                domain_url_id=url_id,
                provider_id=provider_id,
                source_reference=payload.source_reference,
                source_metadata=payload.source_metadata,
                discovered_at=seen_at,
            )
            self._db.commit()
        except Exception:
            self._db.rollback()
            raise

        domain = self._repo.get_domain_by_id(upserted.domain_id)
        web_entity = self._repo.get_web_entity_by_id(upserted.web_entity_id)

        return DomainIngestResponse(
            domain=DomainRead.model_validate(domain),
            web_entity=WebEntityRead.model_validate(web_entity),
            normalized_url=norm.normalized_url,
            created_domain=upserted.created_domain,
            created_web_entity=upserted.created_web_entity,
        )

    def get_domain(self, public_id: uuid.UUID) -> DomainDetailRead:
        domain = self._repo.get_domain_by_public_id(public_id)
        return DomainDetailRead.model_validate(domain)

    def list_domains(
        self,
        status: str | None = None,
        search: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> DomainListResponse:
        items, total = self._repo.list_domains(
            status=status,
            search=search,
            limit=limit,
            offset=offset,
        )
        return DomainListResponse(
            items=[DomainRead.model_validate(item) for item in items],
            total=total,
            limit=limit,
            offset=offset,
        )

    def exclude_domain(
        self,
        public_id: uuid.UUID,
        payload: ExclusionCreateRequest,
    ) -> ExclusionRead:
        try:
            domain = self._repo.get_domain_by_public_id(public_id)
            exclusion = self._repo.create_exclusion(
                domain=domain,
                scope=payload.scope,
                reason_code=payload.reason_code,
                reason_text=payload.reason_text,
                expires_at=payload.expires_at,
                created_by=payload.created_by,
            )
            self._db.commit()
        except Exception:
            self._db.rollback()
            raise

        return ExclusionRead.model_validate(exclusion)

    def revoke_exclusion(
        self,
        exclusion_public_id: uuid.UUID,
        payload: ExclusionRevokeRequest,
    ) -> ExclusionRead:
        try:
            exclusion = self._repo.revoke_exclusion(
                exclusion_public_id=exclusion_public_id,
                revoked_by=payload.revoked_by,
            )
            self._db.commit()
        except Exception:
            self._db.rollback()
            raise

        return ExclusionRead.model_validate(exclusion)