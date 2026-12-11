from decimal import Decimal
import uuid

from pydantic import BaseModel, Field

from app.dtos.common import JobEnqueueResponse
from app.dtos.leads import LeadTier


class EnrichTriggerRequest(BaseModel):
    max_subpages: int = Field(default=3, ge=0, le=8)


class EntityEnrichmentResult(BaseModel):
    web_entity_public_id: uuid.UUID
    status: str
    crawl_status: str | None = None
    pages_fetched: int = 0
    is_ecommerce_shop: bool | None = None
    detected_platform: str | None = None
    total_score: Decimal | None = None
    previous_score: Decimal | None = None
    score_delta: Decimal | None = None
    tier: LeadTier | None = None
    previous_tier: LeadTier | None = None
    promoted_to_tier_a: bool = False
    is_qualified_lead: bool | None = None


PipelineEnqueueResponse = JobEnqueueResponse


class BatchEnqueueResponse(BaseModel):
    enqueued_count: int
    already_queued_count: int
    job_ids: list[uuid.UUID] = Field(default_factory=list)


class PipelineWorkflowStatusRead(BaseModel):
    domains_discovered: int
    entities_total: int
    entities_unanalyzed: int
    entities_crawled: int
    entities_profiled: int
    entities_unscored: int
    leads_scored: int
    qualified_leads: int
    queue_pending: int
    queue_pending_discovery: int
    queue_processing: int
    dataforseo_connected: bool
    hubspot_connected: bool
