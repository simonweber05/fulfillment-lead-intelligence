from datetime import datetime
from decimal import Decimal
import uuid

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.discovery.query_engine import build_query_text, normalize_query_text


class DiscoveryQueryCreateRequest(BaseModel):
    provider_code: str = Field(default="dataforseo", min_length=1, max_length=64)
    query_text: str | None = Field(default=None, min_length=1, max_length=500)
    category: str | None = Field(default=None, max_length=120)
    region: str | None = Field(default=None, max_length=120)
    intent: str | None = Field(default=None, max_length=120)
    country_code: str = Field(default="DE", min_length=2, max_length=2)
    language_code: str = Field(default="de", min_length=2, max_length=10)
    location_parameter: str | None = Field(default=None, max_length=200)
    search_engine: str = Field(default="google", min_length=1, max_length=50)
    priority: int = Field(default=50, ge=0, le=100)
    run_interval_hours: int | None = Field(default=168, ge=1, le=8760)

    @model_validator(mode="after")
    def ensure_query_text_present(self) -> "DiscoveryQueryCreateRequest":
        if self.query_text and self.query_text.strip():
            self.query_text = normalize_query_text(self.query_text)
            return self
        if self.category and self.category.strip():
            self.query_text = build_query_text(
                category=self.category,
                region=self.region,
                intent=self.intent or "Onlineshop",
            )
            return self
        raise ValueError("Entweder 'query_text' oder 'category' muss angegeben werden.")


class DiscoveryQueryBatchCreateRequest(BaseModel):
    provider_code: str = Field(default="dataforseo", min_length=1, max_length=64)
    categories: list[str] = Field(..., min_length=1, max_length=50)
    regions: list[str] = Field(..., min_length=1, max_length=50)
    intents: list[str] | None = Field(default=None, max_length=20)
    country_code: str = Field(default="DE", min_length=2, max_length=2)
    language_code: str = Field(default="de", min_length=2, max_length=10)
    search_engine: str = Field(default="google", min_length=1, max_length=50)
    priority: int = Field(default=50, ge=0, le=100)
    run_interval_hours: int | None = Field(default=168, ge=1, le=8760)


class DiscoveryQueryKPIRead(BaseModel):
    cost_per_discovered_domain: Decimal | None
    cost_per_new_domain: Decimal | None
    cost_per_detected_shop: Decimal | None
    cost_per_qualified_lead: Decimal | None
    new_domain_yield_per_100_results: Decimal | None


class DiscoveryQueryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    public_id: uuid.UUID
    provider_code: str
    query_text: str
    query_hash: str
    category: str | None
    region: str | None
    country_code: str | None
    language_code: str | None
    search_engine: str | None
    is_active: bool
    priority: int
    last_run_at: datetime | None
    next_run_at: datetime | None
    total_runs: int
    total_results: int
    total_domains: int
    total_new_domains: int
    total_shops: int
    total_qualified_leads: int
    total_cost: Decimal
    cost_currency: str
    kpis: DiscoveryQueryKPIRead


class DiscoveryQueryCreateResponse(BaseModel):
    query: DiscoveryQueryRead
    created: bool


class DiscoveryQueryBatchCreateResponse(BaseModel):
    items: list[DiscoveryQueryRead]
    created_count: int
    existing_count: int


class DiscoveryRunTriggerRequest(BaseModel):
    depth: int = Field(default=10, ge=1, le=100)
    auto_enrich: bool = Field(default=False)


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


class DiscoveryRunRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    public_id: uuid.UUID
    provider_code: str
    query_public_id: uuid.UUID | None
    status: str
    external_task_id: str | None
    started_at: datetime | None
    completed_at: datetime | None
    results_received: int
    urls_received: int
    unique_domains_found: int
    new_domains_created: int
    request_cost: Decimal
    cost_currency: str
    error_details: dict | None