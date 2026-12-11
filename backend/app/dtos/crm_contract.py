from datetime import datetime
from decimal import Decimal
from typing import Literal
import uuid

from pydantic import BaseModel, Field

CONTRACT_SCHEMA_VERSION = "fli.lead.v1"

ProcessingState = Literal[
    "analyzed",
    "ready_for_export",
    "synced",
    "sync_failed",
    "excluded",
]


class ContractCompanyData(BaseModel):
    name: str | None = None
    domain: str
    website: str
    legal_form: str | None = None
    vat_id: str | None = None
    postal_code: str | None = None
    city: str | None = None
    country_code: str | None = None
    platform: str | None = None
    sku_count: int | None = None
    sku_bucket: str = "unknown"
    sku_evidence_type: str = "unknown"


class ContractFulfillmentData(BaseModel):
    type: str = "unknown"
    type_evidence_type: str = "unknown"
    monthly_orders_estimate: int | None = None
    monthly_orders_min: int | None = None
    monthly_orders_max: int | None = None
    monthly_order_range: str = "unknown"
    order_evidence_type: str = "unknown"
    warehouse_type: str = "unknown"
    return_process: str = "unknown"
    shipping_carriers: list[str] = Field(default_factory=list)
    marketplaces: list[str] = Field(default_factory=list)
    self_fulfillment_hint: bool = False


class ContractScoresData(BaseModel):
    version: str
    icp_profile_key: str | None = None
    tier: str
    total: Decimal
    fit: Decimal = Decimal("0.00")
    intent: Decimal = Decimal("0.00")
    confidence: Decimal = Decimal("0.00")
    lead_type: str = "unknown"
    is_qualified: bool = False
    top_reasons: list[str] = Field(default_factory=list)
    recommendation: str | None = None


class ContractRevenueData(BaseModel):
    estimated_monthly_eur: Decimal | None = None
    estimated_monthly_orders: int | None = None
    revenue_potential_score: Decimal = Decimal("0.00")
    currency: str = "EUR"


class ContractContactsData(BaseModel):
    primary_email: str | None = None
    primary_phone: str | None = None
    decision_maker_name: str | None = None
    decision_maker_role: str | None = None
    decision_makers: list[dict[str, str]] = Field(default_factory=list)
    emails: list[str] = Field(default_factory=list)
    phones: list[str] = Field(default_factory=list)


class ContractMetadata(BaseModel):
    entity_public_id: uuid.UUID
    domain_public_id: uuid.UUID
    last_enriched_at: datetime | None = None
    scored_at: datetime | None = None
    source: str = "fulfillment-lead-intelligence"
    processing_state: ProcessingState = "analyzed"


class CanonicalLeadContract(BaseModel):
    """
    CRM-unabhängiger, versionierter Lead-Datenvertrag (fli.lead.v1).
    Trennt klar zwischen Unternehmensdaten (company, fulfillment, contacts)
    und Intelligence-Daten (scores, revenue, metadata).
    """

    schema_version: str = CONTRACT_SCHEMA_VERSION
    company: ContractCompanyData
    fulfillment: ContractFulfillmentData
    scores: ContractScoresData
    revenue: ContractRevenueData
    contacts: ContractContactsData
    metadata: ContractMetadata
