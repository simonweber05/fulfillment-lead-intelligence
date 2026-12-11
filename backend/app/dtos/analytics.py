from decimal import Decimal

from pydantic import BaseModel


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
