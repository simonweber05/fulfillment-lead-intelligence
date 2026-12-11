from datetime import datetime
from typing import Literal
import uuid

from pydantic import BaseModel, Field

CrmSyncStatus = Literal["synced", "failed"]


class CrmSyncQualifiedRequest(BaseModel):
    provider: str = Field(default="hubspot", min_length=1, max_length=50)
    limit: int = Field(default=50, ge=1, le=500)
    force_resync: bool = Field(default=False)


class CrmSyncRecordRead(BaseModel):
    public_id: uuid.UUID
    domain_public_id: uuid.UUID
    web_entity_public_id: uuid.UUID
    registrable_domain: str
    crm_provider: str
    external_object_id: str | None
    sync_status: CrmSyncStatus
    last_action: str
    last_error: str | None
    synced_at: datetime


class CrmSyncBatchResponse(BaseModel):
    provider: str
    processed: int
    created: int
    updated: int
    skipped: int
    failed: int
    items: list[CrmSyncRecordRead] = Field(default_factory=list)
