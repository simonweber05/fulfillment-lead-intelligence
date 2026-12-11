from datetime import datetime
from decimal import Decimal
from typing import Any
import uuid

from pydantic import BaseModel, ConfigDict, Field, model_validator


class DiscoveryRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=500)
    region: str | None = Field(default=None, max_length=120)
    country_code: str = Field(default="DE", min_length=2, max_length=2)
    language_code: str = Field(default="de", min_length=2, max_length=10)
    depth: int = Field(default=10, ge=1, le=100)
    search_engine: str = Field(default="google", min_length=1, max_length=50)
    parameters: dict[str, Any] = Field(default_factory=dict)


class DiscoveryResult(BaseModel):
    url: str = Field(..., min_length=1)
    title: str | None = None
    snippet: str | None = None
    position: int | None = Field(default=None, ge=1)
    result_page: int | None = Field(default=None, ge=1)
    provider: str = Field(..., min_length=1)
    external_task_id: str | None = None
    source_reference: str | None = None
    provider_metadata: dict[str, Any] = Field(default_factory=dict)


class DiscoverySearchResponse(BaseModel):
    provider: str = Field(..., min_length=1)
    external_task_id: str | None = None
    results_received: int = Field(..., ge=0)
    request_cost: Decimal = Field(default=Decimal("0.000000"), ge=Decimal("0"))
    cost_currency: str = Field(default="EUR", min_length=3, max_length=3)
    results: list[DiscoveryResult] = Field(default_factory=list)
    raw_metadata: dict[str, Any] = Field(default_factory=dict)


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
        from app.discovery.query_engine import build_query_text, normalize_query_text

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
