from decimal import Decimal, ROUND_HALF_UP

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models.crawler_models import CrawlRun
from app.db.models.discovery_models import DiscoveryRun
from app.db.models.intelligence_models import EntityProfile, LeadScore
from app.db.models.registry_models import Domain
from app.db.session import get_db

router = APIRouter(prefix="/analytics", tags=["analytics"])


class PlatformCountRead(BaseModel):
    platform: str
    count: int


class AnalyticsOverviewRead(BaseModel):
    domains_total: int
    domains_active: int
    domains_unreachable: int
    domains_excluded: int
    entities_crawled: int
    entities_profiled: int
    shops_detected: int
    leads_by_tier: dict[str, int]
    qualified_leads_total: int
    discovery_runs_total: int
    discovery_total_cost_usd: Decimal
    cost_per_qualified_lead: Decimal | None
    top_platforms: list[PlatformCountRead]


@router.get("/overview", response_model=AnalyticsOverviewRead)
def get_analytics_overview(db: Session = Depends(get_db)) -> AnalyticsOverviewRead:
    domains_total = int(db.execute(select(func.count(Domain.id))).scalar_one())
    domains_active = int(
        db.execute(
            select(func.count(Domain.id)).where(Domain.lifecycle_status == "active")
        ).scalar_one()
    )
    domains_unreachable = int(
        db.execute(
            select(func.count(Domain.id)).where(Domain.lifecycle_status == "unreachable")
        ).scalar_one()
    )
    domains_excluded = int(
        db.execute(
            select(func.count(Domain.id)).where(
                Domain.lifecycle_status.in_(("excluded", "blocked"))
            )
        ).scalar_one()
    )

    entities_crawled = int(
        db.execute(
            select(func.count(func.distinct(CrawlRun.web_entity_id))).where(
                CrawlRun.pages_fetched > 0
            )
        ).scalar_one()
    )
    entities_profiled = int(db.execute(select(func.count(EntityProfile.id))).scalar_one())
    shops_detected = int(
        db.execute(
            select(func.count(EntityProfile.id)).where(
                EntityProfile.is_ecommerce_shop.is_(True)
            )
        ).scalar_one()
    )

    leads_by_tier: dict[str, int] = {
        "A": 0,
        "B": 0,
        "C": 0,
        "D": 0,
        "disqualified": 0,
    }
    tier_rows = db.execute(
        select(LeadScore.tier, func.count(LeadScore.id)).group_by(LeadScore.tier)
    ).all()
    for tier_name, cnt in tier_rows:
        if tier_name in leads_by_tier:
            leads_by_tier[str(tier_name)] = int(cnt)

    qualified_leads_total = leads_by_tier["A"] + leads_by_tier["B"]

    discovery_runs_total = int(db.execute(select(func.count(DiscoveryRun.id))).scalar_one())
    raw_total_cost = db.execute(
        select(func.coalesce(func.sum(DiscoveryRun.request_cost), Decimal("0.000000")))
    ).scalar_one()
    discovery_total_cost_usd = Decimal(raw_total_cost).quantize(
        Decimal("0.000001"),
        rounding=ROUND_HALF_UP,
    )

    cost_per_qualified_lead: Decimal | None = None
    if qualified_leads_total > 0:
        cost_per_qualified_lead = (
            discovery_total_cost_usd / Decimal(qualified_leads_total)
        ).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)

    platform_rows = db.execute(
        select(
            EntityProfile.detected_platform,
            func.count(EntityProfile.id).label("cnt"),
        )
        .where(EntityProfile.detected_platform.is_not(None))
        .group_by(EntityProfile.detected_platform)
        .order_by(func.count(EntityProfile.id).desc(), EntityProfile.detected_platform.asc())
        .limit(5)
    ).all()
    top_platforms = [
        PlatformCountRead(platform=str(row[0]), count=int(row[1]))
        for row in platform_rows
    ]

    return AnalyticsOverviewRead(
        domains_total=domains_total,
        domains_active=domains_active,
        domains_unreachable=domains_unreachable,
        domains_excluded=domains_excluded,
        entities_crawled=entities_crawled,
        entities_profiled=entities_profiled,
        shops_detected=shops_detected,
        leads_by_tier=leads_by_tier,
        qualified_leads_total=qualified_leads_total,
        discovery_runs_total=discovery_runs_total,
        discovery_total_cost_usd=discovery_total_cost_usd,
        cost_per_qualified_lead=cost_per_qualified_lead,
        top_platforms=top_platforms,
    )
