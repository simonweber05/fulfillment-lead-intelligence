from datetime import datetime, timezone
from typing import Literal
import uuid

from sqlalchemy.orm import Session

from app.db.models.intelligence_models import LeadScore
from app.scoring.engine import ScoringInput, evaluate_icp_score
from app.scoring.export import LeadExportRow, serialize_leads_to_csv
from app.scoring.repository import ScoringRepository
from app.scoring.schemas import (
    LeadListItemRead,
    LeadListResponse,
    LeadScoreRead,
    LeadTier,
    ScoreReasonRead,
)


class LeadScoringService:
    def __init__(self, db: Session) -> None:
        self._db = db
        self._repo = ScoringRepository(db)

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
            total_score=lead_score.total_score,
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
            shipping_carriers=list(profile.shipping_carriers),
            fulfillment_signals=dict(profile.fulfillment_signals),
            estimated_sku_bucket=profile.estimated_sku_bucket,
        )

        result = evaluate_icp_score(scoring_input)
        scored_at = datetime.now(timezone.utc)

        try:
            lead_score = self._repo.save_lead_score(
                domain=domain,
                web_entity=web_entity,
                profile=profile,
                result=result,
                scored_at=scored_at,
            )
            self._db.commit()
        except Exception:
            self._db.rollback()
            raise

        return self._to_score_read(lead_score, web_entity.public_id, profile.public_id)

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
        limit: int = 50,
        offset: int = 0,
    ) -> LeadListResponse:
        rows, total = self._repo.list_leads(
            tier=tier,
            qualified_only=qualified_only,
            platform=platform,
            promoted_to_tier_a_only=promoted_to_tier_a_only,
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
                shipping_carriers=list(profile.shipping_carriers),
                scoring_version=score.scoring_version,
                total_score=score.total_score,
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
        delimiter: Literal[",", ";"] = ",",
        limit: int = 500,
    ) -> str:
        rows, _ = self._repo.list_leads(
            tier=tier,
            qualified_only=qualified_only,
            platform=platform,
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
