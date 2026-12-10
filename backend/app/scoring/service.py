from datetime import datetime, timezone
from typing import Literal
import uuid

from sqlalchemy.orm import Session

from app.db.models.intelligence_models import LeadScore
from app.extraction.fulfillment_extractor import (
    _sku_count_to_bucket,
    _volume_to_range,
    monthly_orders_to_range,
)
from app.scoring.engine import ScoringInput, evaluate_icp_score
from app.scoring.export import LeadExportRow, serialize_leads_to_csv
from app.scoring.icp_profile import IcpProfileService
from app.scoring.repository import ScoringRepository
from app.scoring.revenue import PricingConfigService, calculate_revenue_potential
from app.scoring.schemas import (
    LeadListItemRead,
    LeadListResponse,
    LeadQualificationResponse,
    LeadQualificationUpdate,
    LeadScoreRead,
    LeadTier,
    ScoreReasonRead,
)


class LeadScoringService:
    def __init__(self, db: Session) -> None:
        self._db = db
        self._repo = ScoringRepository(db)
        self._icp_profiles = IcpProfileService(db)
        self._pricing = PricingConfigService(db)

    @staticmethod
    def _to_score_read(
        lead_score: LeadScore,
        web_entity_public_id: uuid.UUID,
        entity_profile_public_id: uuid.UUID,
    ) -> LeadScoreRead:
        return LeadScoreRead(
            public_id=lead_score.public_id,
            web_entity_public_id=web_entity_public_id,
            entity_profile_public_id=entity_profile_public_id,
            scoring_version=lead_score.scoring_version,
            icp_profile_key=lead_score.icp_profile_key,
            total_score=lead_score.total_score,
            fit_score=lead_score.fit_score,
            intent_score=lead_score.intent_score,
            confidence_score=lead_score.confidence_score,
            lead_type=lead_score.lead_type,  # type: ignore[arg-type]
            sales_recommendation=lead_score.sales_recommendation,
            estimated_monthly_parcels=lead_score.estimated_monthly_parcels,
            estimated_monthly_revenue_eur=lead_score.estimated_monthly_revenue_eur,
            revenue_potential_score=lead_score.revenue_potential_score,
            revenue_calculation_breakdown=dict(lead_score.revenue_calculation_breakdown or {}),
            previous_score=lead_score.previous_score,
            score_delta=lead_score.score_delta,
            tier=lead_score.tier,  # type: ignore[arg-type]
            previous_tier=lead_score.previous_tier,  # type: ignore[arg-type]
            promoted_to_tier_a=lead_score.promoted_to_tier_a,
            is_qualified_lead=lead_score.is_qualified_lead,
            disqualification_reasons=list(lead_score.disqualification_reasons),
            dimension_scores={k: float(v) for k, v in lead_score.dimension_scores.items()},
            score_reasons=[
                ScoreReasonRead.model_validate(item) for item in lead_score.score_reasons
            ],
            scored_at=lead_score.scored_at,
        )

    def score_web_entity(self, web_entity_public_id: uuid.UUID) -> LeadScoreRead:
        web_entity, domain, profile, has_active_exclusion = self._repo.get_scoring_target(
            web_entity_public_id
        )

        scoring_input = ScoringInput(
            domain_lifecycle_status=domain.lifecycle_status,
            has_active_exclusion=has_active_exclusion,
            is_ecommerce_shop=profile.is_ecommerce_shop,
            shop_confidence=profile.shop_confidence,
            detected_platform=profile.detected_platform,
            is_german_relevant=profile.is_german_relevant,
            legal_form=profile.legal_form,
            vat_id=profile.vat_id,
            registration_number=profile.registration_number,
            postal_code=profile.postal_code,
            city=profile.city,
            contact_emails=list(profile.contact_emails),
            contact_phones=list(profile.contact_phones),
            decision_makers=list(profile.decision_makers or []),
            shipping_carriers=list(profile.shipping_carriers),
            fulfillment_signals=dict(profile.fulfillment_signals),
            fulfillment_status=profile.fulfillment_status,
            fulfillment_status_evidence_type=profile.fulfillment_status_evidence_type,
            daily_parcel_volume=profile.daily_parcel_volume,
            parcel_volume_range=profile.parcel_volume_range,
            parcel_volume_evidence_type=profile.parcel_volume_evidence_type,
            estimated_monthly_orders=profile.estimated_monthly_orders,
            monthly_order_range=profile.monthly_order_range,
            monthly_order_evidence_type=profile.monthly_order_evidence_type,
            estimated_sku_count=profile.estimated_sku_count,
            sku_count_evidence_type=profile.sku_count_evidence_type,
            warehouse_type=profile.warehouse_type,
            return_process=profile.return_process,
            marketplaces=list(profile.marketplaces or []),
            growth_signals=list(profile.growth_signals or []),
            estimated_sku_bucket=profile.estimated_sku_bucket,
        )

        active_profile_key, active_profile_config = self._icp_profiles.get_active_config()
        result = evaluate_icp_score(scoring_input, profile_config=active_profile_config)
        pricing_cfg = self._pricing.ensure_active_config()
        revenue = calculate_revenue_potential(
            daily_parcel_volume=profile.daily_parcel_volume,
            parcel_volume_range=profile.parcel_volume_range,
            estimated_monthly_orders=profile.estimated_monthly_orders,
            monthly_order_range=profile.monthly_order_range,
            working_days_per_month=pricing_cfg.working_days_per_month,
            pick_pack_fee_eur=pricing_cfg.pick_pack_fee_eur,
            monthly_storage_fee_eur=pricing_cfg.monthly_storage_fee_eur,
            monthly_base_fee_eur=pricing_cfg.monthly_base_fee_eur,
            target_monthly_revenue_eur=pricing_cfg.target_monthly_revenue_eur,
        )
        scored_at = datetime.now(timezone.utc)

        try:
            lead_score = self._repo.save_lead_score(
                domain=domain,
                web_entity=web_entity,
                profile=profile,
                result=result,
                scored_at=scored_at,
                icp_profile_key=active_profile_key,
                revenue=revenue,
            )
            self._db.commit()
        except Exception:
            self._db.rollback()
            raise

        return self._to_score_read(lead_score, web_entity.public_id, profile.public_id)

    def update_lead_qualification(
        self,
        web_entity_public_id: uuid.UUID,
        payload: LeadQualificationUpdate,
    ) -> LeadQualificationResponse:
        web_entity, _domain, profile, _has_exclusion = self._repo.get_scoring_target(
            web_entity_public_id
        )
        now = datetime.now(timezone.utc)

        try:
            if payload.sales_status is not None:
                profile.sales_status = payload.sales_status
                profile.sales_status_updated_at = now
            if payload.next_action is not None:
                profile.next_action = payload.next_action.strip() or None
            if payload.internal_notes is not None:
                profile.internal_notes = payload.internal_notes.strip() or None

            if payload.overrides is not None:
                override_updates = payload.overrides.model_dump(exclude_none=True)
                merged_overrides = dict(profile.manual_overrides or {})
                for key, val in override_updates.items():
                    cleaned = val.strip() if isinstance(val, str) else val
                    merged_overrides[key] = cleaned
                    setattr(profile, key, cleaned)

                if "fulfillment_status" in override_updates:
                    profile.fulfillment_status_evidence_type = (
                        "unknown"
                        if override_updates["fulfillment_status"] == "unknown"
                        else "verified"
                    )

                if "daily_parcel_volume" in override_updates:
                    vol = int(override_updates["daily_parcel_volume"])
                    if vol > 0:
                        inferred_range = _volume_to_range(vol)
                        profile.parcel_volume_range = inferred_range
                        merged_overrides["parcel_volume_range"] = inferred_range
                        profile.parcel_volume_evidence_type = "verified"
                        if "estimated_monthly_orders" not in override_updates:
                            inferred_monthly = vol * 22
                            profile.estimated_monthly_orders = inferred_monthly
                            profile.monthly_order_range = monthly_orders_to_range(inferred_monthly)
                            profile.monthly_order_evidence_type = "verified"
                            merged_overrides["estimated_monthly_orders"] = inferred_monthly
                            merged_overrides["monthly_order_range"] = profile.monthly_order_range
                    else:
                        profile.daily_parcel_volume = None
                        merged_overrides.pop("daily_parcel_volume", None)
                elif "parcel_volume_range" in override_updates:
                    profile.parcel_volume_evidence_type = (
                        "unknown"
                        if override_updates["parcel_volume_range"] == "unknown"
                        else "verified"
                    )

                if "estimated_monthly_orders" in override_updates:
                    mo = int(override_updates["estimated_monthly_orders"])
                    if mo > 0:
                        inferred_mo_range = monthly_orders_to_range(mo)
                        profile.monthly_order_range = inferred_mo_range
                        merged_overrides["monthly_order_range"] = inferred_mo_range
                        profile.monthly_order_evidence_type = "verified"
                    else:
                        profile.estimated_monthly_orders = None
                        merged_overrides.pop("estimated_monthly_orders", None)
                elif "monthly_order_range" in override_updates:
                    profile.monthly_order_evidence_type = (
                        "unknown"
                        if override_updates["monthly_order_range"] == "unknown"
                        else "verified"
                    )

                if "estimated_sku_count" in override_updates:
                    skus = int(override_updates["estimated_sku_count"])
                    if skus > 0:
                        bucket = _sku_count_to_bucket(skus)
                        profile.estimated_sku_bucket = bucket
                        merged_overrides["estimated_sku_bucket"] = bucket
                        profile.sku_count_evidence_type = "verified"
                    else:
                        profile.estimated_sku_count = None
                        merged_overrides.pop("estimated_sku_count", None)

                merged_overrides["updated_at"] = now.isoformat()
                profile.manual_overrides = merged_overrides

            profile.updated_at = now
            self._db.commit()
            self._db.refresh(profile)
        except Exception:
            self._db.rollback()
            raise

        updated_score: LeadScoreRead | None = None
        if payload.rescore:
            updated_score = self.score_web_entity(web_entity_public_id)

        return LeadQualificationResponse(
            web_entity_public_id=web_entity.public_id,
            sales_status=profile.sales_status,  # type: ignore[arg-type]
            next_action=profile.next_action,
            internal_notes=profile.internal_notes,
            manual_overrides=dict(profile.manual_overrides or {}),
            score=updated_score,
        )

    def rescore_all_leads(self, *, limit: int | None = None) -> dict[str, object]:
        """
        Bewertet alle vorhandenen EntityProfiles mit dem aktuell aktiven ICP-Profil
        und Preismodell neu (ohne neue Crawls/Extraktionen).
        """
        active_profile_key, active_profile_config = self._icp_profiles.get_active_config()
        pricing_cfg = self._pricing.ensure_active_config()
        targets = self._repo.list_all_scoring_targets(limit=limit)
        scored_at = datetime.now(timezone.utc)

        tier_counts: dict[str, int] = {
            "A": 0,
            "B": 0,
            "C": 0,
            "D": 0,
            "disqualified": 0,
        }
        rescored = 0

        try:
            for web_entity, domain, profile, has_active_exclusion in targets:
                scoring_input = ScoringInput(
                    domain_lifecycle_status=domain.lifecycle_status,
                    has_active_exclusion=has_active_exclusion,
                    is_ecommerce_shop=profile.is_ecommerce_shop,
                    shop_confidence=profile.shop_confidence,
                    detected_platform=profile.detected_platform,
                    is_german_relevant=profile.is_german_relevant,
                    legal_form=profile.legal_form,
                    vat_id=profile.vat_id,
                    registration_number=profile.registration_number,
                    postal_code=profile.postal_code,
                    city=profile.city,
                    contact_emails=list(profile.contact_emails),
                    contact_phones=list(profile.contact_phones),
                    decision_makers=list(profile.decision_makers or []),
                    shipping_carriers=list(profile.shipping_carriers),
                    fulfillment_signals=dict(profile.fulfillment_signals),
                    fulfillment_status=profile.fulfillment_status,
                    fulfillment_status_evidence_type=profile.fulfillment_status_evidence_type,
                    daily_parcel_volume=profile.daily_parcel_volume,
                    parcel_volume_range=profile.parcel_volume_range,
                    parcel_volume_evidence_type=profile.parcel_volume_evidence_type,
                    estimated_monthly_orders=profile.estimated_monthly_orders,
                    monthly_order_range=profile.monthly_order_range,
                    monthly_order_evidence_type=profile.monthly_order_evidence_type,
                    estimated_sku_count=profile.estimated_sku_count,
                    sku_count_evidence_type=profile.sku_count_evidence_type,
                    warehouse_type=profile.warehouse_type,
                    return_process=profile.return_process,
                    marketplaces=list(profile.marketplaces or []),
                    growth_signals=list(profile.growth_signals or []),
                    estimated_sku_bucket=profile.estimated_sku_bucket,
                )
                result = evaluate_icp_score(scoring_input, profile_config=active_profile_config)
                revenue = calculate_revenue_potential(
                    daily_parcel_volume=profile.daily_parcel_volume,
                    parcel_volume_range=profile.parcel_volume_range,
                    estimated_monthly_orders=profile.estimated_monthly_orders,
                    monthly_order_range=profile.monthly_order_range,
                    working_days_per_month=pricing_cfg.working_days_per_month,
                    pick_pack_fee_eur=pricing_cfg.pick_pack_fee_eur,
                    monthly_storage_fee_eur=pricing_cfg.monthly_storage_fee_eur,
                    monthly_base_fee_eur=pricing_cfg.monthly_base_fee_eur,
                    target_monthly_revenue_eur=pricing_cfg.target_monthly_revenue_eur,
                )
                self._repo.save_lead_score(
                    domain=domain,
                    web_entity=web_entity,
                    profile=profile,
                    result=result,
                    scored_at=scored_at,
                    icp_profile_key=active_profile_key,
                    revenue=revenue,
                )
                if result.tier in tier_counts:
                    tier_counts[result.tier] += 1
                rescored += 1
            self._db.commit()
        except Exception:
            self._db.rollback()
            raise

        return {
            "rescored_count": rescored,
            "icp_profile_key": active_profile_key,
            "tier_counts": tier_counts,
        }

    def get_score(self, web_entity_public_id: uuid.UUID) -> LeadScoreRead:
        lead_score, entity_uuid, profile_uuid = self._repo.get_score_by_web_entity_public_id(
            web_entity_public_id
        )
        return self._to_score_read(lead_score, entity_uuid, profile_uuid)

    def list_leads(
        self,
        *,
        tier: LeadTier | None = None,
        qualified_only: bool = False,
        platform: str | None = None,
        promoted_to_tier_a_only: bool = False,
        lead_type: str | None = None,
        sales_status: str | None = None,
        monthly_order_range: str | None = None,
        sku_filter: str | None = None,
        min_monthly_revenue_eur: float | None = None,
        search: str | None = None,
        sort_by: str = "score_desc",
        limit: int = 50,
        offset: int = 0,
    ) -> LeadListResponse:
        rows, total = self._repo.list_leads(
            tier=tier,
            qualified_only=qualified_only,
            platform=platform,
            promoted_to_tier_a_only=promoted_to_tier_a_only,
            lead_type=lead_type,
            sales_status=sales_status,
            monthly_order_range=monthly_order_range,
            sku_filter=sku_filter,
            min_monthly_revenue_eur=min_monthly_revenue_eur,  # type: ignore[arg-type]
            search=search,
            sort_by=sort_by,
            limit=limit,
            offset=offset,
        )
        items = [
            LeadListItemRead(
                public_id=score.public_id,
                web_entity_public_id=entity.public_id,
                domain_public_id=domain.public_id,
                registrable_domain=domain.registrable_domain,
                canonical_url=entity.canonical_url,
                legal_name=profile.legal_name,
                detected_platform=profile.detected_platform,
                postal_code=profile.postal_code,
                city=profile.city,
                contact_emails=list(profile.contact_emails),
                contact_phones=list(profile.contact_phones or []),
                decision_makers_count=len(profile.decision_makers or []),
                shipping_carriers=list(profile.shipping_carriers),
                fulfillment_status=profile.fulfillment_status,
                parcel_volume_range=profile.parcel_volume_range,
                estimated_sku_count=profile.estimated_sku_count,
                sku_count_evidence_type=profile.sku_count_evidence_type,
                estimated_monthly_orders=profile.estimated_monthly_orders,
                monthly_order_range=profile.monthly_order_range,
                monthly_order_evidence_type=profile.monthly_order_evidence_type,
                sales_status=profile.sales_status,  # type: ignore[arg-type]
                next_action=profile.next_action,
                scoring_version=score.scoring_version,
                icp_profile_key=score.icp_profile_key,
                total_score=score.total_score,
                fit_score=score.fit_score,
                intent_score=score.intent_score,
                confidence_score=score.confidence_score,
                lead_type=score.lead_type,  # type: ignore[arg-type]
                sales_recommendation=score.sales_recommendation,
                estimated_monthly_parcels=score.estimated_monthly_parcels,
                estimated_monthly_revenue_eur=score.estimated_monthly_revenue_eur,
                revenue_potential_score=score.revenue_potential_score,
                previous_score=score.previous_score,
                score_delta=score.score_delta,
                tier=score.tier,  # type: ignore[arg-type]
                previous_tier=score.previous_tier,  # type: ignore[arg-type]
                promoted_to_tier_a=score.promoted_to_tier_a,
                is_qualified_lead=score.is_qualified_lead,
                dimension_scores={k: float(v) for k, v in score.dimension_scores.items()},
                disqualification_reasons=list(score.disqualification_reasons),
                scored_at=score.scored_at,
            )
            for score, entity, domain, profile in rows
        ]
        return LeadListResponse(
            items=items,
            total=total,
            limit=limit,
            offset=offset,
        )

    def export_leads_csv(
        self,
        *,
        tier: LeadTier | None = None,
        qualified_only: bool = True,
        platform: str | None = None,
        search: str | None = None,
        delimiter: Literal[",", ";"] = ",",
        limit: int = 500,
    ) -> str:
        rows, _ = self._repo.list_leads(
            tier=tier,
            qualified_only=qualified_only,
            platform=platform,
            search=search,
            limit=limit,
            offset=0,
        )
        export_rows = [
            LeadExportRow(
                tier=score.tier,
                total_score=score.total_score,
                registrable_domain=domain.registrable_domain,
                canonical_url=entity.canonical_url,
                legal_name=profile.legal_name,
                legal_form=profile.legal_form,
                detected_platform=profile.detected_platform,
                postal_code=profile.postal_code,
                city=profile.city,
                country_code=profile.country_code or domain.country_code,
                contact_emails=list(profile.contact_emails),
                contact_phones=list(profile.contact_phones),
                decision_makers=list(profile.decision_makers or []),
                shipping_carriers=list(profile.shipping_carriers),
                self_fulfillment_hint=bool(
                    (profile.fulfillment_signals or {}).get("self_fulfillment_hint")
                ),
                vat_id=profile.vat_id,
                score_reasons=list(score.score_reasons),
                scored_at=score.scored_at,
            )
            for score, entity, domain, profile in rows
        ]
        return serialize_leads_to_csv(export_rows, delimiter=delimiter)
