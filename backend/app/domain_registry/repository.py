from dataclasses import dataclass
from datetime import datetime, timezone
import uuid

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.db.models.registry_models import (
    DiscoveryProvider,
    Domain,
    DomainDiscovery,
    DomainExclusion,
    DomainUrl,
    WebEntity,
)
from app.domain_registry.normalizer import NormalizationResult


class DomainNotFoundError(LookupError):
    pass


class ExclusionNotFoundError(LookupError):
    pass


class ActiveExclusionConflictError(ValueError):
    pass


class UnknownProviderError(ValueError):
    pass


@dataclass(frozen=True)
class UpsertedRegistryRecords:
    domain_id: int
    web_entity_id: int
    created_domain: bool
    created_web_entity: bool


class DomainRegistryRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    def get_active_provider_id(self, provider_code: str) -> int:
        stmt = select(DiscoveryProvider.id).where(
            DiscoveryProvider.code == provider_code,
            DiscoveryProvider.is_active.is_(True),
        )
        provider_id = self._db.execute(stmt).scalar_one_or_none()
        if provider_id is None:
            raise UnknownProviderError(f"Unbekannter oder inaktiver Provider: {provider_code}")
        return provider_id

    def upsert_domain_and_entity(
        self,
        norm: NormalizationResult,
        seen_at: datetime,
    ) -> UpsertedRegistryRecords:
        self._db.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(lower(:registrable_domain)))"),
            {"registrable_domain": norm.registrable_domain},
        )

        domain_row = self._db.execute(
            text(
                """
                SELECT id, discovery_count
                FROM registry.upsert_domain(
                    CAST(:registrable_domain AS citext),
                    :ascii_domain,
                    :unicode_domain,
                    CAST(:top_level_domain AS citext),
                    NULL,
                    :seen_at
                )
                """
            ),
            {
                "registrable_domain": norm.registrable_domain,
                "ascii_domain": norm.ascii_domain,
                "unicode_domain": norm.unicode_domain,
                "top_level_domain": norm.top_level_domain,
                "seen_at": seen_at,
            },
        ).one()

        web_entity_row = self._db.execute(
            text(
                """
                SELECT id, discovery_count
                FROM registry.upsert_web_entity(
                    :domain_id,
                    CAST(:entity_key AS citext),
                    CAST(:canonical_host AS citext),
                    CAST(:entity_type AS registry.web_entity_type),
                    :canonical_url,
                    :platform,
                    :platform_tenant_id,
                    :preferred_scheme,
                    :seen_at
                )
                """
            ),
            {
                "domain_id": domain_row.id,
                "entity_key": norm.entity_key,
                "canonical_host": norm.canonical_host,
                "entity_type": norm.entity_type,
                "canonical_url": norm.canonical_url,
                "platform": norm.platform,
                "platform_tenant_id": norm.platform_tenant_id,
                "preferred_scheme": norm.preferred_scheme,
                "seen_at": seen_at,
            },
        ).one()

        return UpsertedRegistryRecords(
            domain_id=domain_row.id,
            web_entity_id=web_entity_row.id,
            created_domain=domain_row.discovery_count == 1,
            created_web_entity=web_entity_row.discovery_count == 1,
        )

    def upsert_domain_url(
        self,
        domain_id: int,
        web_entity_id: int,
        raw_url: str,
        norm: NormalizationResult,
        seen_at: datetime,
    ) -> int:
        stmt = (
            pg_insert(DomainUrl)
            .values(
                domain_id=domain_id,
                web_entity_id=web_entity_id,
                url=raw_url.strip(),
                normalized_url=norm.normalized_url,
                url_hash=norm.url_hash,
                host=norm.host,
                path=norm.path,
                query_string=norm.query_string,
                is_canonical=False,
                is_homepage=False,
                first_seen_at=seen_at,
                last_seen_at=seen_at,
            )
            .on_conflict_do_update(
                index_elements=[DomainUrl.url_hash],
                set_={
                    "last_seen_at": func.greatest(DomainUrl.last_seen_at, seen_at),
                    "web_entity_id": func.coalesce(DomainUrl.web_entity_id, web_entity_id),
                },
            )
            .returning(DomainUrl.id)
        )
        return self._db.execute(stmt).scalar_one()

    def insert_discovery_event(
        self,
        domain_id: int,
        web_entity_id: int,
        domain_url_id: int,
        provider_id: int,
        source_reference: str | None,
        source_metadata: dict[str, object],
        discovered_at: datetime,
    ) -> None:
        event = DomainDiscovery(
            domain_id=domain_id,
            web_entity_id=web_entity_id,
            domain_url_id=domain_url_id,
            provider_id=provider_id,
            source_reference=source_reference,
            source_metadata=source_metadata,
            discovered_at=discovered_at,
        )
        self._db.add(event)

    def get_domain_by_id(self, domain_id: int) -> Domain:
        stmt = (
            select(Domain)
            .options(selectinload(Domain.web_entities), selectinload(Domain.exclusions))
            .where(Domain.id == domain_id)
        )
        domain = self._db.execute(stmt).scalar_one_or_none()
        if domain is None:
            raise DomainNotFoundError(f"Domain ID {domain_id} nicht gefunden.")
        return domain

    def get_domain_by_public_id(self, public_id: uuid.UUID) -> Domain:
        stmt = (
            select(Domain)
            .options(selectinload(Domain.web_entities), selectinload(Domain.exclusions))
            .where(Domain.public_id == public_id)
        )
        domain = self._db.execute(stmt).scalar_one_or_none()
        if domain is None:
            raise DomainNotFoundError(f"Domain {public_id} nicht gefunden.")
        return domain

    def get_web_entity_by_id(self, web_entity_id: int) -> WebEntity:
        stmt = select(WebEntity).where(WebEntity.id == web_entity_id)
        return self._db.execute(stmt).scalar_one()

    def list_domains(
        self,
        status: str | None = None,
        search: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[Domain], int]:
        filters = []
        if status:
            filters.append(Domain.lifecycle_status == status)
        if search:
            pattern = f"%{search.strip().lower()}%"
            filters.append(Domain.ascii_domain.like(pattern))

        count_stmt = select(func.count(Domain.id)).where(*filters)
        total = self._db.execute(count_stmt).scalar_one()

        items_stmt = (
            select(Domain)
            .options(selectinload(Domain.web_entities))
            .where(*filters)
            .order_by(Domain.last_seen_at.desc(), Domain.id.desc())
            .limit(limit)
            .offset(offset)
        )
        items = list(self._db.execute(items_stmt).scalars().all())
        return items, total

    def create_exclusion(
        self,
        domain: Domain,
        scope: str,
        reason_code: str,
        reason_text: str | None,
        expires_at: datetime | None,
        created_by: str,
    ) -> DomainExclusion:
        now = datetime.now(timezone.utc)
        exclusion = DomainExclusion(
            domain_id=domain.id,
            scope=scope,
            reason_code=reason_code,
            reason_text=reason_text,
            expires_at=expires_at,
            created_by=created_by,
            created_at=now,
        )
        self._db.add(exclusion)

        try:
            self._db.flush()
        except IntegrityError as exc:
            if "uq_domain_exclusions_active_scope" in str(exc.orig):
                raise ActiveExclusionConflictError(
                    f"Für Scope '{scope}' existiert bereits eine aktive Sperre."
                ) from exc
            raise

        if scope == "all":
            self._db.execute(
                update(Domain)
                .where(Domain.id == domain.id)
                .values(
                    lifecycle_status="excluded",
                    excluded_at=now,
                    exclusion_reason=reason_code,
                )
            )

        self._db.refresh(exclusion)
        return exclusion

    def revoke_exclusion(
        self,
        exclusion_public_id: uuid.UUID,
        revoked_by: str,
    ) -> DomainExclusion:
        stmt = (
            select(DomainExclusion)
            .options(selectinload(DomainExclusion.domain))
            .where(DomainExclusion.public_id == exclusion_public_id)
        )
        exclusion = self._db.execute(stmt).scalar_one_or_none()
        if exclusion is None:
            raise ExclusionNotFoundError(f"Sperre {exclusion_public_id} nicht gefunden.")

        if exclusion.revoked_at is not None:
            raise ActiveExclusionConflictError("Diese Sperre wurde bereits aufgehoben.")

        now = datetime.now(timezone.utc)
        exclusion.revoked_at = now
        exclusion.revoked_by = revoked_by
        self._db.flush()

        if exclusion.scope == "all" and exclusion.domain.lifecycle_status == "excluded":
            other_active_all = self._db.execute(
                select(func.count(DomainExclusion.id)).where(
                    DomainExclusion.domain_id == exclusion.domain_id,
                    DomainExclusion.scope == "all",
                    DomainExclusion.revoked_at.is_(None),
                )
            ).scalar_one()

            if other_active_all == 0:
                next_status = "active" if exclusion.domain.analysis_count > 0 else "discovered"
                self._db.execute(
                    update(Domain)
                    .where(Domain.id == exclusion.domain_id)
                    .values(
                        lifecycle_status=next_status,
                        excluded_at=None,
                        exclusion_reason=None,
                    )
                )

        self._db.refresh(exclusion)
        return exclusion