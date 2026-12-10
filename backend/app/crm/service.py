from datetime import datetime, timezone
import uuid

from sqlalchemy.orm import Session

from app.crm.base import (
    CrmLeadPayload,
    CrmSyncError,
    compute_lead_payload_hash,
)
from app.crm.registry import CrmConnectorRegistry
from app.crm.repository import CrmSyncRepository
from app.crm.schemas import CrmSyncBatchResponse, CrmSyncRecordRead
from app.db.models.intelligence_models import CrmSyncRecord, EntityProfile, LeadScore
from app.db.models.registry_models import Domain, WebEntity
from app.scoring.export import extract_top_reasons


class CrmSyncService:
    def __init__(
        self,
        db: Session,
        connector_registry: CrmConnectorRegistry,
    ) -> None:
        self._db = db
        self._registry = connector_registry
        self._repo = CrmSyncRepository(db)

    @staticmethod
    def _build_payload(
        score: LeadScore,
        entity: WebEntity,
        domain: Domain,
        profile: EntityProfile,
    ) -> CrmLeadPayload:
        primary_email = next(
            (e.strip() for e in (profile.contact_emails or []) if isinstance(e, str) and e.strip()),
            None,
        )
        primary_phone = next(
            (p.strip() for p in (profile.contact_phones or []) if isinstance(p, str) and p.strip()),
            None,
        )
        primary_dm = (profile.decision_makers or [{}])[0] if profile.decision_makers else {}
        dm_name = str(primary_dm.get("name", "")).strip() or None
        dm_role = str(primary_dm.get("role", "")).strip() or None

        return CrmLeadPayload(
            registrable_domain=domain.registrable_domain,
            canonical_url=entity.canonical_url,
            tier=score.tier,
            total_score=score.total_score,
            legal_name=profile.legal_name,
            legal_form=profile.legal_form,
            detected_platform=profile.detected_platform,
            postal_code=profile.postal_code,
            city=profile.city,
            country_code=profile.country_code or domain.country_code,
            contact_email=primary_email,
            contact_phone=primary_phone,
            decision_maker_name=dm_name,
            decision_maker_role=dm_role,
            shipping_carriers=list(profile.shipping_carriers or []),
            self_fulfillment_hint=bool(
                (profile.fulfillment_signals or {}).get("self_fulfillment_hint")
            ),
            fulfillment_status=profile.fulfillment_status,
            lead_type=score.lead_type,
            fit_score=score.fit_score,
            intent_score=score.intent_score,
            confidence_score=score.confidence_score,
            estimated_monthly_orders=profile.estimated_monthly_orders,
            monthly_order_range=profile.monthly_order_range,
            estimated_sku_count=profile.estimated_sku_count,
            estimated_monthly_revenue_eur=score.estimated_monthly_revenue_eur,
            vat_id=profile.vat_id,
            top_reasons=extract_top_reasons(list(score.score_reasons or []), limit=3),
        )

    @staticmethod
    def _to_record_read(
        record: CrmSyncRecord,
        domain: Domain,
        entity: WebEntity,
    ) -> CrmSyncRecordRead:
        return CrmSyncRecordRead(
            public_id=record.public_id,
            domain_public_id=domain.public_id,
            web_entity_public_id=entity.public_id,
            registrable_domain=domain.registrable_domain,
            crm_provider=record.crm_provider,
            external_object_id=record.external_object_id,
            sync_status=record.sync_status,  # type: ignore[arg-type]
            last_action=record.last_action,
            last_error=record.last_error,
            synced_at=record.synced_at,
        )

    async def sync_qualified_leads(
        self,
        *,
        provider: str = "hubspot",
        limit: int = 50,
        force_resync: bool = False,
    ) -> CrmSyncBatchResponse:
        connector = self._registry.get(provider)
        connector.validate_configuration()
        provider_code = connector.provider_code
        candidates = self._repo.get_qualified_leads_for_sync(limit=limit)

        created = 0
        updated = 0
        skipped = 0
        failed = 0
        items: list[CrmSyncRecordRead] = []

        for score, entity, domain, profile in candidates:
            payload = self._build_payload(score, entity, domain, profile)
            payload_hash = compute_lead_payload_hash(payload)
            existing = self._repo.get_existing_record(
                crm_provider=provider_code,
                domain_id=domain.id,
            )

            if (
                existing is not None
                and existing.sync_status == "synced"
                and existing.payload_hash == payload_hash
                and not force_resync
            ):
                skipped += 1
                items.append(self._to_record_read(existing, domain, entity))
                continue

            now = datetime.now(timezone.utc)
            try:
                upsert_res = await connector.upsert_lead(payload)
                record = self._repo.upsert_sync_record(
                    domain_id=domain.id,
                    web_entity_id=entity.id,
                    lead_score_id=score.id,
                    crm_provider=provider_code,
                    external_object_id=upsert_res.external_object_id,
                    sync_status="synced",
                    last_action=upsert_res.action,
                    payload_hash=payload_hash,
                    last_error=None,
                    synced_at=now,
                )
                self._db.commit()
                if upsert_res.action == "created":
                    created += 1
                else:
                    updated += 1
                items.append(self._to_record_read(record, domain, entity))
            except CrmSyncError as exc:
                record = self._repo.upsert_sync_record(
                    domain_id=domain.id,
                    web_entity_id=entity.id,
                    lead_score_id=score.id,
                    crm_provider=provider_code,
                    external_object_id=existing.external_object_id if existing else None,
                    sync_status="failed",
                    last_action="failed",
                    payload_hash=payload_hash,
                    last_error=str(exc)[:1000],
                    synced_at=now,
                )
                self._db.commit()
                failed += 1
                items.append(self._to_record_read(record, domain, entity))

        return CrmSyncBatchResponse(
            provider=provider_code,
            processed=len(candidates),
            created=created,
            updated=updated,
            skipped=skipped,
            failed=failed,
            items=items,
        )

    async def sync_single_lead(
        self,
        web_entity_public_id: uuid.UUID,
        *,
        provider: str = "hubspot",
        force_resync: bool = True,
    ) -> CrmSyncRecordRead:
        connector = self._registry.get(provider)
        connector.validate_configuration()
        provider_code = connector.provider_code

        target = self._repo.get_lead_for_sync_by_entity(web_entity_public_id)
        if target is None:
            raise LookupError(
                f"Für WebEntity {web_entity_public_id} existiert noch kein bewerteter Lead."
            )
        score, entity, domain, profile = target
        payload = self._build_payload(score, entity, domain, profile)
        payload_hash = compute_lead_payload_hash(payload)
        existing = self._repo.get_existing_record(
            crm_provider=provider_code,
            domain_id=domain.id,
        )

        if (
            existing is not None
            and existing.sync_status == "synced"
            and existing.payload_hash == payload_hash
            and not force_resync
        ):
            return self._to_record_read(existing, domain, entity)

        now = datetime.now(timezone.utc)
        try:
            upsert_res = await connector.upsert_lead(payload)
            record = self._repo.upsert_sync_record(
                domain_id=domain.id,
                web_entity_id=entity.id,
                lead_score_id=score.id,
                crm_provider=provider_code,
                external_object_id=upsert_res.external_object_id,
                sync_status="synced",
                last_action=upsert_res.action,
                payload_hash=payload_hash,
                last_error=None,
                synced_at=now,
            )
            self._db.commit()
            return self._to_record_read(record, domain, entity)
        except CrmSyncError as exc:
            record = self._repo.upsert_sync_record(
                domain_id=domain.id,
                web_entity_id=entity.id,
                lead_score_id=score.id,
                crm_provider=provider_code,
                external_object_id=existing.external_object_id if existing else None,
                sync_status="failed",
                last_action="failed",
                payload_hash=payload_hash,
                last_error=str(exc)[:1000],
                synced_at=now,
            )
            self._db.commit()
            return self._to_record_read(record, domain, entity)

    def list_sync_records(
        self,
        *,
        provider: str | None = None,
        sync_status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[CrmSyncRecordRead]:
        rows = self._repo.list_sync_records(
            provider=provider,
            sync_status=sync_status,
            limit=limit,
            offset=offset,
        )
        return [self._to_record_read(rec, dom, ent) for rec, dom, ent in rows]
