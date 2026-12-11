from decimal import Decimal
import uuid

from pydantic import BaseModel, Field


class DiscoveryCampaignRequest(BaseModel):
    provider_code: str = Field(default="dataforseo", min_length=1, max_length=64)
    categories: list[str] = Field(..., min_length=1, max_length=50)
    regions: list[str] = Field(default_factory=list, max_length=30)
    intents: list[str] = Field(default_factory=lambda: ["Onlineshop"], min_length=1, max_length=10)
    depth: int = Field(default=50, ge=10, le=100)
    auto_enrich: bool = Field(default=True)
    skip_already_run: bool = Field(default=True)
    country_code: str = Field(default="DE", min_length=2, max_length=2)
    language_code: str = Field(default="de", min_length=2, max_length=10)
    search_engine: str = Field(default="google", min_length=1, max_length=50)


class DiscoveryCampaignPreviewResponse(BaseModel):
    provider_code: str
    total_combinations: int
    queries_to_run: int
    already_run_skipped: int
    depth: int
    estimated_max_results: int
    estimated_cost_usd: Decimal
    sample_queries: list[str] = Field(default_factory=list)


class DiscoveryCampaignLaunchResponse(BaseModel):
    provider_code: str
    total_combinations: int
    queries_created: int
    queries_enqueued: int
    already_run_skipped: int
    already_queued_skipped: int
    depth: int
    auto_enrich: bool
    estimated_cost_usd: Decimal
    job_ids: list[uuid.UUID] = Field(default_factory=list)
