from datetime import datetime, timezone
from typing import Any, Literal
import uuid

from pydantic import BaseModel, Field

JobType = Literal[
    "discovery.run_query",
    "discovery.dispatch_due",
    "crawler.crawl_entity",
    "extraction.extract_entity",
    "scoring.score_entity",
    "pipeline.enrich_entity",
    "saas.discover_niche",
    "saas.refresh_shop_crawler",
    "saas.enrich_shop_traffic",
    "saas.deliver_webhook",
]

JobStatus = Literal[
    "queued",
    "running",
    "completed",
    "retrying",
    "dead_letter",
    "cancelled",
]


class JobMessage(BaseModel):
    job_id: uuid.UUID = Field(default_factory=uuid.uuid4)
    job_type: JobType
    payload: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str | None = None
    attempt: int = Field(default=1, ge=1)
    max_attempts: int = Field(default=3, ge=1, le=10)
    enqueued_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    correlation_id: str | None = None


class JobRecord(BaseModel):
    job_id: uuid.UUID
    job_type: str
    status: JobStatus
    attempt: int
    max_attempts: int
    enqueued_at: str
    updated_at: str
    payload: dict[str, Any] = Field(default_factory=dict)
    result: dict[str, Any] | None = None
    last_error: str | None = None


class CancelJobsResponse(BaseModel):
    cancelled_count: int
    cancelled_from_pending: int
    cancelled_from_delayed: int
    cleared_processing: int = 0
    cancelled_job_ids: list[str] = Field(default_factory=list)
    provider_filter: str | None = None
