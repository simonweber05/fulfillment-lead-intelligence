from datetime import datetime, timezone
from decimal import Decimal
import uuid

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session

from app.db.models.discovery_models import DiscoveryQuery
from app.db.models.extraction_models import EntityProfile
from app.db.models.scoring_models import LeadScore
from app.db.models.registry_models import Domain, DomainDiscovery, DomainExclusion, WebEntity
from app.scoring.engine import ScoringResult
from app.scoring.revenue import RevenueEstimate


class ScoringTargetNotFoundError(LookupError):
    pass


class MissingEntityProfileError(ValueError):
    pass


class ScoringRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    def get_scoring_target(
        self,
        web_entity_public_id: uuid.UUID,
    ) -> tuple[WebEntity, Domain, EntityProfile, bool]:
        stmt = (
            select(WebEntity, Domain)
            .join(Domain, Domain.id == WebEntity.domain_id)
            .where(WebEntity.public_id == web_entity_public_id)
        )
        row = self._db.execute(stmt).one_or_none()
        if row is None:
            raise ScoringTargetNotFoundError(
                f"WebEntity {web_entity_public_id} nicht gefunden."
            )
        web_entity, domain = row[0], row[1]

        profile_stmt = select(EntityProfile).where(
            EntityProfile.web_entity_id == web_entity.id
        )
        profile = self._db.execute(profile_stmt).scalar_one_or_none()
        if profile is None:
            raise MissingEntityProfileError(
                f"Für WebEntity {web_entity_public_id} existiert noch kein EntityProfile."
            )

        now = datetime.now(timezone.utc)
        exclusion_count = self._db.execute(
            select(func.count(DomainExclusion.id)).where(
                DomainExclusion.domain_id == domain.id,
                DomainExclusion.scope.in_(("all", "sales")),
                DomainExclusion.revoked_at.is_(None),
                or_(
                    DomainExclusion.expires_at.is_(None),
                    DomainExclusion.expires_at > now,
                ),
            )
        ).scalar_one()

        return web_entity, domain, profile, exclusion_count > 0

    def list_all_scoring_targets(
        self,
        *,
        limit: int | None = None,
    ) -> list[tuple[WebEntity, Domain, EntityProfile, bool]]:
        stmt = (
            select(WebEntity, Domain, EntityProfile)
            .join(Domain, Domain.id == WebEntity.domain_id)
            .join(EntityProfile, EntityProfile.web_entity_id == WebEntity.id)
            .order_by(EntityProfile.id.asc())
        )
        if limit is not None:
            stmt = stmt.limit(limit)
        rows = list(self._db.execute(stmt).all())
        if not rows:
            return []

        now = datetime.now(timezone.utc)
        excluded_domain_ids = set(
            self._db.execute(
                select(DomainExclusion.domain_id).where(
                    DomainExclusion.scope.in_(("all", "sales")),
                    DomainExclusion.revoked_at.is_(None),
                    or_(
                        DomainExclusion.expires_at.is_(None),
                        DomainExclusion.expires_at > now,
                    ),
                )
            )
            .scalars()
            .all()
        )
        return [
            (r[0], r[1], r[2], r[1].id in excluded_domain_ids)
            for r in rows
        ]

    def save_lead_score(
        self,
        *,
        domain: Domain,
        web_entity: WebEntity,
        profile: EntityProfile,
        result: ScoringResult,
        scored_at: datetime,
        icp_profile_key: str | None = None,
        revenue: RevenueEstimate | None = None,
    ) -> LeadScore:
        existing_stmt = select(LeadScore).where(
            LeadScore.web_entity_id == web_entity.id
        )
        lead_score = self._db.execute(existing_stmt).scalar_one_or_none()
        was_qualified_before = bool(lead_score.is_qualified_lead) if lead_score is not None else False

        est_parcels = revenue.estimated_monthly_parcels if revenue is not None else None
        est_revenue = revenue.estimated_monthly_revenue_eur if revenue is not None else None
        rev_score = revenue.revenue_potential_score if revenue is not None else Decimal("0.00")
        rev_breakdown = dict(revenue.breakdown) if revenue is not None else {}

        if lead_score is None:
            lead_score = LeadScore(
                domain_id=domain.id,
                web_entity_id=web_entity.id,
                entity_profile_id=profile.id,
                scoring_version=result.scoring_version,
                icp_profile_key=icp_profile_key,
                total_score=result.total_score,
                fit_score=result.fit_score,
                intent_score=result.intent_score,
                confidence_score=result.confidence_score,
                lead_type=result.lead_type,
                sales_recommendation=result.sales_recommendation,
                estimated_monthly_parcels=est_parcels,
                estimated_monthly_revenue_eur=est_revenue,
                revenue_potential_score=rev_score,
                revenue_calculation_breakdown=rev_breakdown,
                previous_score=None,
                score_delta=None,
                tier=result.tier,
                previous_tier=None,
                promoted_to_tier_a=False,
                is_qualified_lead=result.is_qualified_lead,
                disqualification_reasons=list(result.disqualification_reasons),
                dimension_scores=dict(result.dimension_scores),
                score_reasons=[r.to_dict() for r in result.score_reasons],
                scored_at=scored_at,
                created_at=scored_at,
                updated_at=scored_at,
            )
            self._db.add(lead_score)
        else:
            prev_score = lead_score.total_score
            prev_tier = lead_score.tier
            score_delta = (result.total_score - prev_score).quantize(Decimal("0.01"))
            promoted = prev_tier != "A" and result.tier == "A"

            lead_score.entity_profile_id = profile.id
            lead_score.scoring_version = result.scoring_version
            lead_score.icp_profile_key = icp_profile_key
            lead_score.previous_score = prev_score
            lead_score.score_delta = score_delta
            lead_score.total_score = result.total_score
            lead_score.fit_score = result.fit_score
            lead_score.intent_score = result.intent_score
            lead_score.confidence_score = result.confidence_score
            lead_score.lead_type = result.lead_type
            lead_score.sales_recommendation = result.sales_recommendation
            lead_score.estimated_monthly_parcels = est_parcels
            lead_score.estimated_monthly_revenue_eur = est_revenue
            lead_score.revenue_potential_score = rev_score
            lead_score.revenue_calculation_breakdown = rev_breakdown
            lead_score.previous_tier = prev_tier
            lead_score.tier = result.tier
            lead_score.promoted_to_tier_a = promoted
            lead_score.is_qualified_lead = result.is_qualified_lead
            lead_score.disqualification_reasons = list(result.disqualification_reasons)
            lead_score.dimension_scores = dict(result.dimension_scores)
            lead_score.score_reasons = [r.to_dict() for r in result.score_reasons]
            lead_score.scored_at = scored_at

        self._db.flush()

        # Bei erstmaliger Qualifizierung KPI total_qualified_leads auf verknüpften Queries erhöhen
        if not was_qualified_before and result.is_qualified_lead:
            query_ids_stmt = (
                select(DomainDiscovery.query_id)
                .where(
                    DomainDiscovery.query_id.is_not(None),
                    or_(
                        DomainDiscovery.web_entity_id == web_entity.id,
                        and_(
                            DomainDiscovery.web_entity_id.is_(None),
                            DomainDiscovery.domain_id == domain.id,
                        ),
                    ),
                )
                .distinct()
            )
            query_ids = list(self._db.execute(query_ids_stmt).scalars().all())
            if query_ids:
                self._db.execute(
                    update(DiscoveryQuery)
                    .where(DiscoveryQuery.id.in_(query_ids))
                    .values(
                        total_qualified_leads=DiscoveryQuery.total_qualified_leads + 1
                    )
                )

        self._db.flush()
        self._db.refresh(lead_score)
        return lead_score

    def get_score_by_web_entity_public_id(
        self,
        web_entity_public_id: uuid.UUID,
    ) -> tuple[LeadScore, uuid.UUID, uuid.UUID]:
        stmt = (
            select(LeadScore, WebEntity.public_id, EntityProfile.public_id)
            .join(WebEntity, WebEntity.id == LeadScore.web_entity_id)
            .join(EntityProfile, EntityProfile.id == LeadScore.entity_profile_id)
            .where(WebEntity.public_id == web_entity_public_id)
        )
        row = self._db.execute(stmt).one_or_none()
        if row is None:
            raise ScoringTargetNotFoundError(
                f"Für WebEntity {web_entity_public_id} existiert noch kein Lead-Score."
            )
        return row[0], row[1], row[2]

    def list_leads(
        self,
        *,
        tier: str | None = None,
        qualified_only: bool = False,
        platform: str | None = None,
        promoted_to_tier_a_only: bool = False,
        lead_type: str | None = None,
        sales_status: str | None = None,
        monthly_order_range: str | None = None,
        sku_filter: str | None = None,
        min_monthly_revenue_eur: Decimal | None = None,
        search: str | None = None,
        sort_by: str = "score_desc",
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[tuple[LeadScore, WebEntity, Domain, EntityProfile]], int]:
        filters = []
        if tier is not None:
            filters.append(LeadScore.tier == tier)
        if qualified_only:
            filters.append(LeadScore.is_qualified_lead.is_(True))
        if platform is not None:
            filters.append(func.lower(EntityProfile.detected_platform) == platform.strip().lower())
        if promoted_to_tier_a_only:
            filters.append(LeadScore.promoted_to_tier_a.is_(True))
        if lead_type is not None:
            filters.append(LeadScore.lead_type == lead_type)
        if sales_status is not None:
            filters.append(EntityProfile.sales_status == sales_status)
        if monthly_order_range is not None:
            filters.append(EntityProfile.monthly_order_range == monthly_order_range)
        if search is not None and search.strip():
            pattern = f"%{search.strip()}%"
            filters.append(
                or_(
                    Domain.registrable_domain.ilike(pattern),
                    EntityProfile.legal_name.ilike(pattern),
                    EntityProfile.city.ilike(pattern),
                    EntityProfile.postal_code.ilike(pattern),
                    EntityProfile.detected_platform.ilike(pattern),
                )
            )
        if min_monthly_revenue_eur is not None:
            filters.append(
                and_(
                    LeadScore.estimated_monthly_revenue_eur.is_not(None),
                    LeadScore.estimated_monthly_revenue_eur >= min_monthly_revenue_eur,
                )
            )
        if sku_filter == "ideal_20_500":
            filters.append(
                and_(
                    EntityProfile.estimated_sku_count.is_not(None),
                    EntityProfile.estimated_sku_count >= 20,
                    EntityProfile.estimated_sku_count <= 500,
                )
            )
        elif sku_filter == "under_20":
            filters.append(
                and_(
                    EntityProfile.estimated_sku_count.is_not(None),
                    EntityProfile.estimated_sku_count < 20,
                )
            )
        elif sku_filter == "over_500":
            filters.append(
                and_(
                    EntityProfile.estimated_sku_count.is_not(None),
                    EntityProfile.estimated_sku_count > 500,
                )
            )
        elif sku_filter == "unknown":
            filters.append(EntityProfile.estimated_sku_count.is_(None))

        count_stmt = (
            select(func.count(LeadScore.id))
            .join(WebEntity, WebEntity.id == LeadScore.web_entity_id)
            .join(Domain, Domain.id == WebEntity.domain_id)
            .join(EntityProfile, EntityProfile.id == LeadScore.entity_profile_id)
            .where(*filters)
        )
        total = int(self._db.execute(count_stmt).scalar_one())

        order_clauses: dict[str, tuple[object, ...]] = {
            "score_desc": (
                LeadScore.total_score.desc(),
                LeadScore.scored_at.desc(),
                LeadScore.id.asc(),
            ),
            "score_asc": (
                LeadScore.total_score.asc(),
                LeadScore.id.asc(),
            ),
            "revenue_desc": (
                LeadScore.estimated_monthly_revenue_eur.desc().nullslast(),
                LeadScore.total_score.desc(),
                LeadScore.id.asc(),
            ),
            "revenue_asc": (
                LeadScore.estimated_monthly_revenue_eur.asc().nullslast(),
                LeadScore.total_score.desc(),
                LeadScore.id.asc(),
            ),
            "orders_desc": (
                EntityProfile.estimated_monthly_orders.desc().nullslast(),
                LeadScore.total_score.desc(),
                LeadScore.id.asc(),
            ),
            "orders_asc": (
                EntityProfile.estimated_monthly_orders.asc().nullslast(),
                LeadScore.total_score.desc(),
                LeadScore.id.asc(),
            ),
            "skus_desc": (
                EntityProfile.estimated_sku_count.desc().nullslast(),
                LeadScore.total_score.desc(),
                LeadScore.id.asc(),
            ),
            "skus_asc": (
                EntityProfile.estimated_sku_count.asc().nullslast(),
                LeadScore.total_score.desc(),
                LeadScore.id.asc(),
            ),
            "name_asc": (
                func.lower(func.coalesce(EntityProfile.legal_name, Domain.registrable_domain)).asc(),
                LeadScore.id.asc(),
            ),
            "scored_desc": (
                LeadScore.scored_at.desc(),
                LeadScore.total_score.desc(),
                LeadScore.id.asc(),
            ),
        }
        chosen_order = order_clauses.get(sort_by, order_clauses["score_desc"])

        items_stmt = (
            select(LeadScore, WebEntity, Domain, EntityProfile)
            .join(WebEntity, WebEntity.id == LeadScore.web_entity_id)
            .join(Domain, Domain.id == LeadScore.domain_id)
            .join(EntityProfile, EntityProfile.id == LeadScore.entity_profile_id)
            .where(*filters)
            .order_by(*chosen_order)
        )
        if limit > 0:
            items_stmt = items_stmt.limit(limit).offset(offset)
        rows = list(self._db.execute(items_stmt).all())
        return [(r[0], r[1], r[2], r[3]) for r in rows], total
