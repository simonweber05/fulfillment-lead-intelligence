from datetime import datetime, timezone
import uuid

from sqlalchemy.orm import Session

from app.crm.base import (
    CrmLeadPayload,
    CrmSyncError,
    compute_lead_payload_hash,
)
from app.crm.contract import (
    CanonicalLeadContract,
    build_canonical_lead_contract,
)
from app.crm.field_mapping import (
    CrmFieldMappingRead,
    CrmFieldMappingService,
    CrmFieldMappingUpdate,
    FieldMappingRule,
    apply_field_mappings,
)
from app.crm.registry import CrmConnectorRegistry
from app.crm.repository import CrmSyncRepository
from app.crm.schemas import CrmSyncBatchResponse, CrmSyncRecordRead
from app.db.models.crm_models import CrmSyncRecord
from app.db.models.extraction_models import EntityProfile
from app.db.models.registry_models import Domain, WebEntity
from app.db.models.scoring_models import LeadScore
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
        self._mappings = CrmFieldMappingService(db)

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

    def _build_payload_with_mapping(
        self,
        *,
        provider_code: str,
        score: LeadScore,
        entity: WebEntity,
        domain: Domain,
        profile: EntityProfile,
        mapping_rules: list[FieldMappingRule],
        include_summary_description: bool,
    ) -> CrmLeadPayload:
        base_payload = self._build_payload(score, entity, domain, profile)
        contract = build_canonical_lead_contract(
            score=score,
            entity=entity,
            domain=domain,
            profile=profile,
        )
        mapped_props = apply_field_mappings(contract, mapping_rules)
        return CrmLeadPayload(
            registrable_domain=base_payload.registrable_domain,
            canonical_url=base_payload.canonical_url,
            tier=base_payload.tier,
            total_score=base_payload.total_score,
            legal_name=base_payload.legal_name,
            legal_form=base_payload.legal_form,
            detected_platform=base_payload.detected_platform,
            postal_code=base_payload.postal_code,
            city=base_payload.city,
            country_code=base_payload.country_code,
            contact_email=base_payload.contact_email,
            contact_phone=base_payload.contact_phone,
            decision_maker_name=base_payload.decision_maker_name,
            decision_maker_role=base_payload.decision_maker_role,
            shipping_carriers=base_payload.shipping_carriers,
            self_fulfillment_hint=base_payload.self_fulfillment_hint,
            fulfillment_status=base_payload.fulfillment_status,
            lead_type=base_payload.lead_type,
            fit_score=base_payload.fit_score,
            intent_score=base_payload.intent_score,
            confidence_score=base_payload.confidence_score,
            estimated_monthly_orders=base_payload.estimated_monthly_orders,
            monthly_order_range=base_payload.monthly_order_range,
            estimated_sku_count=base_payload.estimated_sku_count,
            estimated_monthly_revenue_eur=base_payload.estimated_monthly_revenue_eur,
            vat_id=base_payload.vat_id,
            top_reasons=base_payload.top_reasons,
            mapped_properties=mapped_props,
            include_summary_description=include_summary_description,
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
        mapping_cfg = self._mappings.get_mapping(provider_code)
        candidates = self._repo.get_qualified_leads_for_sync(limit=limit)
        return await self._sync_candidate_batch(
            connector=connector,
            provider_code=provider_code,
            candidates=candidates,
            mapping_rules=mapping_cfg.mappings,
            include_summary_description=mapping_cfg.include_summary_description,
            force_resync=force_resync,
        )

    async def retry_failed_syncs(
        self,
        *,
        provider: str = "hubspot",
        limit: int = 50,
    ) -> CrmSyncBatchResponse:
        connector = self._registry.get(provider)
        connector.validate_configuration()
        provider_code = connector.provider_code
        mapping_cfg = self._mappings.get_mapping(provider_code)
        candidates = self._repo.get_failed_leads_for_retry(
            crm_provider=provider_code,
            limit=limit,
        )
        return await self._sync_candidate_batch(
            connector=connector,
            provider_code=provider_code,
            candidates=candidates,
            mapping_rules=mapping_cfg.mappings,
            include_summary_description=mapping_cfg.include_summary_description,
            force_resync=True,
        )

    async def _sync_candidate_batch(
        self,
        *,
        connector,
        provider_code: str,
        candidates: list[tuple[LeadScore, WebEntity, Domain, EntityProfile]],
        mapping_rules: list[FieldMappingRule],
        include_summary_description: bool,
        force_resync: bool,
    ) -> CrmSyncBatchResponse:
        created = 0
        updated = 0
        skipped = 0
        failed = 0
        items: list[CrmSyncRecordRead] = []

        for score, entity, domain, profile in candidates:
            payload = self._build_payload_with_mapping(
                provider_code=provider_code,
                score=score,
                entity=entity,
                domain=domain,
                profile=profile,
                mapping_rules=mapping_rules,
                include_summary_description=include_summary_description,
            )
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
        mapping_cfg = self._mappings.get_mapping(provider_code)
        payload = self._build_payload_with_mapping(
            provider_code=provider_code,
            score=score,
            entity=entity,
            domain=domain,
            profile=profile,
            mapping_rules=mapping_cfg.mappings,
            include_summary_description=mapping_cfg.include_summary_description,
        )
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

    def get_lead_contract(
        self,
        web_entity_public_id: uuid.UUID,
        *,
        provider: str = "hubspot",
    ) -> CanonicalLeadContract:
        target = self._repo.get_lead_for_sync_by_entity(web_entity_public_id)
        if target is None:
            raise LookupError(
                f"Für WebEntity {web_entity_public_id} existiert noch kein bewerteter Lead."
            )
        score, entity, domain, profile = target
        sync_rec = self._repo.get_existing_record(
            crm_provider=provider.strip().lower(),
            domain_id=domain.id,
        )
        return build_canonical_lead_contract(
            score=score,
            entity=entity,
            domain=domain,
            profile=profile,
            sync_record=sync_rec,
        )

    def list_lead_contracts(
        self,
        *,
        qualified_only: bool = True,
        tier: str | None = None,
        provider: str = "hubspot",
        limit: int = 50,
    ) -> list[CanonicalLeadContract]:
        rows = self._repo.list_leads_for_contracts(
            qualified_only=qualified_only,
            tier=tier,
            limit=limit,
        )
        provider_key = provider.strip().lower()
        contracts: list[CanonicalLeadContract] = []
        for score, entity, domain, profile in rows:
            sync_rec = self._repo.get_existing_record(
                crm_provider=provider_key,
                domain_id=domain.id,
            )
            contracts.append(
                build_canonical_lead_contract(
                    score=score,
                    entity=entity,
                    domain=domain,
                    profile=profile,
                    sync_record=sync_rec,
                )
            )
        return contracts

    def get_field_mapping(self, provider: str) -> CrmFieldMappingRead:
        return self._mappings.get_mapping(provider)

    def update_field_mapping(
        self,
        provider: str,
        payload: CrmFieldMappingUpdate,
    ) -> CrmFieldMappingRead:
        return self._mappings.update_mapping(provider, payload)
