from decimal import Decimal
import uuid

from pydantic import BaseModel, Field

from app.scoring.schemas import LeadTier
from app.workers.queue import JobRecord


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


class PipelineEnqueueResponse(BaseModel):
    job: JobRecord
    created: bool


class BatchEnqueueResponse(BaseModel):
    enqueued_count: int
    already_queued_count: int
    job_ids: list[uuid.UUID] = Field(default_factory=list)
