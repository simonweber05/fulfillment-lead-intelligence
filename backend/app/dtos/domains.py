from datetime import datetime
from typing import Literal
import uuid

from pydantic import BaseModel, ConfigDict, Field

from app.dtos.exclusions import ExclusionRead

DomainLifecycleStatus = Literal[
    "discovered",
    "queued",
    "analyzing",
    "active",
    "inactive",
    "unreachable",
    "parked",
    "redirected",
    "excluded",
    "blocked",
    "error",
]


class DomainIngestRequest(BaseModel):
    url: str = Field(..., min_length=1, max_length=2048)
    source: str = Field(default="manual", min_length=1, max_length=64)
    source_reference: str | None = Field(default=None, max_length=512)
    source_metadata: dict[str, object] = Field(default_factory=dict)


class WebEntityRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    public_id: uuid.UUID
    entity_key: str
    canonical_host: str
    entity_type: str
    platform: str | None
    platform_tenant_id: str | None
    canonical_url: str
    discovery_count: int
    first_seen_at: datetime
    last_seen_at: datetime


class DomainRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    public_id: uuid.UUID
    registrable_domain: str
    ascii_domain: str
    unicode_domain: str | None
    top_level_domain: str
    lifecycle_status: str
    analysis_status: str
    discovery_count: int
    analysis_count: int
    priority: int
    first_seen_at: datetime
    last_seen_at: datetime
    excluded_at: datetime | None
    exclusion_reason: str | None
    web_entities: list[WebEntityRead] = Field(default_factory=list)


class DomainDetailRead(DomainRead):
    exclusions: list[ExclusionRead] = Field(default_factory=list)


class DomainIngestResponse(BaseModel):
    domain: DomainRead
    web_entity: WebEntityRead
    normalized_url: str
    created_domain: bool
    created_web_entity: bool


class DomainListResponse(BaseModel):
    items: list[DomainRead]
    total: int
    limit: int
    offset: int
