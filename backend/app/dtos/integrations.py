from datetime import datetime

from pydantic import BaseModel, Field


class IntegrationCatalogItem(BaseModel):
    provider: str
    display_name: str
    category: str
    description: str
    credential_label: str
    credential_placeholder: str
    requires_login: bool = False
    login_label: str | None = None
    login_placeholder: str | None = None
    supports_live_sync: bool = False


class IntegrationRead(BaseModel):
    provider: str
    display_name: str
    category: str
    description: str
    credential_label: str
    credential_placeholder: str
    requires_login: bool = False
    login_label: str | None = None
    login_placeholder: str | None = None
    supports_live_sync: bool = False
    is_connected: bool = False
    login: str | None = None
    masked_token: str | None = None
    settings: dict[str, object] = Field(default_factory=dict)
    last_tested_at: datetime | None = None
    last_error: str | None = None
    updated_at: datetime | None = None


class IntegrationUpdate(BaseModel):
    login: str | None = Field(default=None, max_length=255)
    access_token: str = Field(min_length=4, max_length=2048)
    settings: dict[str, object] = Field(default_factory=dict)
