from datetime import datetime
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models.crm_models import CrmSyncRecord
from app.db.models.extraction_models import EntityProfile
from app.db.models.scoring_models import LeadScore
from app.db.models.registry_models import Domain, WebEntity


class CrmSyncRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    def get_qualified_leads_for_sync(
        self,
        *,
        limit: int = 50,
    ) -> list[tuple[LeadScore, WebEntity, Domain, EntityProfile]]:
        stmt = (
            select(LeadScore, WebEntity, Domain, EntityProfile)
            .join(WebEntity, WebEntity.id == LeadScore.web_entity_id)
            .join(Domain, Domain.id == LeadScore.domain_id)
            .join(EntityProfile, EntityProfile.id == LeadScore.entity_profile_id)
            .where(LeadScore.is_qualified_lead.is_(True))
            .order_by(
                LeadScore.total_score.desc(),
                LeadScore.scored_at.desc(),
                LeadScore.id.asc(),
            )
        )
        rows = list(self._db.execute(stmt).all())

        # Deduplizierung pro Domain (bei mehreren Hosted-Entities gewinnt der höchste Score)
        deduped: list[tuple[LeadScore, WebEntity, Domain, EntityProfile]] = []
        seen_domain_ids: set[int] = set()
        for score, entity, domain, profile in rows:
            if domain.id in seen_domain_ids:
                continue
            seen_domain_ids.add(domain.id)
            deduped.append((score, entity, domain, profile))
            if len(deduped) >= limit:
                break
        return deduped

    def get_lead_for_sync_by_entity(
        self,
        web_entity_public_id: uuid.UUID,
    ) -> tuple[LeadScore, WebEntity, Domain, EntityProfile] | None:
        stmt = (
            select(LeadScore, WebEntity, Domain, EntityProfile)
            .join(WebEntity, WebEntity.id == LeadScore.web_entity_id)
            .join(Domain, Domain.id == LeadScore.domain_id)
            .join(EntityProfile, EntityProfile.id == LeadScore.entity_profile_id)
            .where(WebEntity.public_id == web_entity_public_id)
        )
        row = self._db.execute(stmt).one_or_none()
        if row is None:
            return None
        return row[0], row[1], row[2], row[3]

    def get_failed_leads_for_retry(
        self,
        *,
        crm_provider: str,
        limit: int = 50,
    ) -> list[tuple[LeadScore, WebEntity, Domain, EntityProfile]]:
        stmt = (
            select(LeadScore, WebEntity, Domain, EntityProfile)
            .join(CrmSyncRecord, CrmSyncRecord.web_entity_id == LeadScore.web_entity_id)
            .join(WebEntity, WebEntity.id == LeadScore.web_entity_id)
            .join(Domain, Domain.id == LeadScore.domain_id)
            .join(EntityProfile, EntityProfile.id == LeadScore.entity_profile_id)
            .where(
                CrmSyncRecord.crm_provider == crm_provider.strip().lower(),
                CrmSyncRecord.sync_status == "failed",
            )
            .order_by(CrmSyncRecord.synced_at.asc())
            .limit(limit)
        )
        rows = list(self._db.execute(stmt).all())
        return [(r[0], r[1], r[2], r[3]) for r in rows]

    def list_leads_for_contracts(
        self,
        *,
        qualified_only: bool = True,
        tier: str | None = None,
        limit: int = 50,
    ) -> list[tuple[LeadScore, WebEntity, Domain, EntityProfile]]:
        filters = []
        if qualified_only:
            filters.append(LeadScore.is_qualified_lead.is_(True))
        if tier:
            filters.append(LeadScore.tier == tier)
        stmt = (
            select(LeadScore, WebEntity, Domain, EntityProfile)
            .join(WebEntity, WebEntity.id == LeadScore.web_entity_id)
            .join(Domain, Domain.id == LeadScore.domain_id)
            .join(EntityProfile, EntityProfile.id == LeadScore.entity_profile_id)
            .where(*filters)
            .order_by(LeadScore.total_score.desc(), LeadScore.scored_at.desc())
            .limit(limit)
        )
        rows = list(self._db.execute(stmt).all())
        return [(r[0], r[1], r[2], r[3]) for r in rows]

    def get_existing_record(
        self,
        *,
        crm_provider: str,
        domain_id: int,
    ) -> CrmSyncRecord | None:
        stmt = select(CrmSyncRecord).where(
            CrmSyncRecord.crm_provider == crm_provider,
            CrmSyncRecord.domain_id == domain_id,
        )
        return self._db.execute(stmt).scalar_one_or_none()

    def upsert_sync_record(
        self,
        *,
        domain_id: int,
        web_entity_id: int,
        lead_score_id: int,
        crm_provider: str,
        external_object_id: str | None,
        sync_status: str,
        last_action: str,
        payload_hash: str,
        last_error: str | None,
        synced_at: datetime,
    ) -> CrmSyncRecord:
        record = self.get_existing_record(crm_provider=crm_provider, domain_id=domain_id)
        if record is None:
            record = CrmSyncRecord(
                domain_id=domain_id,
                web_entity_id=web_entity_id,
                lead_score_id=lead_score_id,
                crm_provider=crm_provider,
                external_object_id=external_object_id,
                sync_status=sync_status,
                last_action=last_action,
                payload_hash=payload_hash,
                last_error=last_error,
                synced_at=synced_at,
                created_at=synced_at,
                updated_at=synced_at,
            )
            self._db.add(record)
        else:
            record.web_entity_id = web_entity_id
            record.lead_score_id = lead_score_id
            if external_object_id is not None:
                record.external_object_id = external_object_id
            record.sync_status = sync_status
            record.last_action = last_action
            record.payload_hash = payload_hash
            record.last_error = last_error
            record.synced_at = synced_at

        self._db.flush()
        self._db.refresh(record)
        return record

    def list_sync_records(
        self,
        *,
        provider: str | None = None,
        sync_status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[tuple[CrmSyncRecord, Domain, WebEntity]]:
        filters = []
        if provider:
            filters.append(CrmSyncRecord.crm_provider == provider.strip().lower())
        if sync_status:
            filters.append(CrmSyncRecord.sync_status == sync_status)

        stmt = (
            select(CrmSyncRecord, Domain, WebEntity)
            .join(Domain, Domain.id == CrmSyncRecord.domain_id)
            .join(WebEntity, WebEntity.id == CrmSyncRecord.web_entity_id)
            .where(*filters)
            .order_by(CrmSyncRecord.synced_at.desc(), CrmSyncRecord.id.desc())
            .limit(limit)
            .offset(offset)
        )
        rows = list(self._db.execute(stmt).all())
        return [(r[0], r[1], r[2]) for r in rows]
