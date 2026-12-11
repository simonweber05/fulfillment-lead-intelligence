from datetime import datetime
from typing import Literal
import uuid

from pydantic import BaseModel, ConfigDict, Field

ExclusionScope = Literal["analysis", "monitoring", "sales", "all"]


class ExclusionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    public_id: uuid.UUID
    scope: str
    reason_code: str
    reason_text: str | None
    expires_at: datetime | None
    created_by: str
    created_at: datetime
    revoked_by: str | None
    revoked_at: datetime | None


class ExclusionCreateRequest(BaseModel):
    scope: ExclusionScope = "all"
    reason_code: str = Field(..., min_length=1, max_length=50)
    reason_text: str | None = Field(default=None, max_length=1000)
    expires_at: datetime | None = None
    created_by: str = Field(default="api_user", min_length=1, max_length=120)


class ExclusionRevokeRequest(BaseModel):
    revoked_by: str = Field(default="api_user", min_length=1, max_length=120)
