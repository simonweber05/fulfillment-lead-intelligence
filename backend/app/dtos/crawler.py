from datetime import datetime
import uuid

from pydantic import BaseModel, ConfigDict, Field


class FetchResult(BaseModel):
    requested_url: str
    final_url: str
    status_code: int
    content_type: str | None
    text: str
    redirect_chain: list[str]
    duration_ms: int


class CrawlTriggerRequest(BaseModel):
    max_subpages: int = Field(default=3, ge=0, le=8)


class FetchedPageRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    public_id: uuid.UUID
    page_category: str
    requested_url: str
    final_url: str
    http_status: int
    content_type: str | None
    content_hash: str
    title: str | None
    meta_description: str | None
    fetch_duration_ms: int
    fetched_at: datetime


class CrawlRunRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    public_id: uuid.UUID
    web_entity_public_id: uuid.UUID
    status: str
    target_url: str
    final_url: str | None
    robots_allowed: bool | None
    pages_fetched: int
    error_code: str | None
    error_message: str | None
    started_at: datetime
    completed_at: datetime | None
    pages: list[FetchedPageRead] = Field(default_factory=list)
