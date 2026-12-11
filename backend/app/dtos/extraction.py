from datetime import datetime
from decimal import Decimal
import uuid

from pydantic import BaseModel, ConfigDict, Field


class DecisionMakerRead(BaseModel):
    name: str
    role: str


class GrowthSignalRead(BaseModel):
    key: str
    label: str
    evidence_type: str = "verified"
    source_url: str | None = None


class ExtractionEvidenceRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    public_id: uuid.UUID
    signal_category: str
    signal_key: str
    signal_value: str
    evidence_type: str = "verified"
    confidence: Decimal
    source_url: str
    page_category: str
    evidence_snippet: str
    created_at: datetime | None = None


class EntityProfileRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    public_id: uuid.UUID
    web_entity_public_id: uuid.UUID
    is_ecommerce_shop: bool
    shop_confidence: Decimal
    detected_platform: str | None
    platform_confidence: Decimal
    is_german_relevant: bool
    legal_name: str | None
    legal_form: str | None
    vat_id: str | None
    registration_court: str | None
    registration_number: str | None
    contact_emails: list[str]
    contact_phones: list[str]
    decision_makers: list[DecisionMakerRead] = Field(default_factory=list)
    street_address: str | None
    postal_code: str | None
    city: str | None
    country_code: str | None
    shipping_carriers: list[str]
    fulfillment_signals: dict[str, object]
    fulfillment_status: str = "unknown"
    fulfillment_status_evidence_type: str = "unknown"
    daily_parcel_volume: int | None = None
    parcel_volume_range: str = "unknown"
    parcel_volume_evidence_type: str = "unknown"
    warehouse_type: str = "unknown"
    return_process: str = "unknown"
    marketplaces: list[str] = Field(default_factory=list)
    growth_signals: list[GrowthSignalRead] = Field(default_factory=list)
    estimated_sku_bucket: str
    estimated_sku_count: int | None = None
    sku_count_evidence_type: str = "unknown"
    estimated_monthly_orders: int | None = None
    monthly_order_range: str = "unknown"
    monthly_order_evidence_type: str = "unknown"
    manual_overrides: dict[str, object] = Field(default_factory=dict)
    sales_status: str = "new"
    next_action: str | None = None
    internal_notes: str | None = None
    sales_status_updated_at: datetime | None = None
    extracted_at: datetime
    evidences: list[ExtractionEvidenceRead] = Field(default_factory=list)
