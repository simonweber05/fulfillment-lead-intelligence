from datetime import datetime
from decimal import Decimal
from typing import Literal
import uuid

from pydantic import BaseModel, ConfigDict, Field

LeadTier = Literal["A", "B", "C", "D", "disqualified"]
LeadTypeLiteral = Literal["new_fulfillment", "fulfillment_switch", "unknown"]
SalesStatusLiteral = Literal[
    "new",
    "review",
    "contacted",
    "interested",
    "qualified",
    "disqualified",
    "won",
    "lost",
]


class ScoreReasonRead(BaseModel):
    dimension: str
    code: str
    points: float
    reason: str


class LeadScoreRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    public_id: uuid.UUID
    web_entity_public_id: uuid.UUID
    entity_profile_public_id: uuid.UUID
    scoring_version: str
    icp_profile_key: str | None = None
    total_score: Decimal
    fit_score: Decimal = Decimal("0.00")
    intent_score: Decimal = Decimal("0.00")
    confidence_score: Decimal = Decimal("0.00")
    lead_type: LeadTypeLiteral = "unknown"
    sales_recommendation: str | None = None
    estimated_monthly_parcels: int | None = None
    estimated_monthly_revenue_eur: Decimal | None = None
    revenue_potential_score: Decimal = Decimal("0.00")
    revenue_calculation_breakdown: dict[str, object] = Field(default_factory=dict)
    previous_score: Decimal | None = None
    score_delta: Decimal | None = None
    tier: LeadTier
    previous_tier: LeadTier | None = None
    promoted_to_tier_a: bool = False
    is_qualified_lead: bool
    disqualification_reasons: list[str] = Field(default_factory=list)
    dimension_scores: dict[str, float] = Field(default_factory=dict)
    score_reasons: list[ScoreReasonRead] = Field(default_factory=list)
    scored_at: datetime


class LeadListItemRead(BaseModel):
    public_id: uuid.UUID
    web_entity_public_id: uuid.UUID
    domain_public_id: uuid.UUID
    registrable_domain: str
    canonical_url: str
    legal_name: str | None
    detected_platform: str | None
    postal_code: str | None
    city: str | None
    contact_emails: list[str] = Field(default_factory=list)
    contact_phones: list[str] = Field(default_factory=list)
    decision_makers_count: int = 0
    shipping_carriers: list[str] = Field(default_factory=list)
    fulfillment_status: str = "unknown"
    parcel_volume_range: str = "unknown"
    estimated_sku_count: int | None = None
    sku_count_evidence_type: str = "unknown"
    estimated_monthly_orders: int | None = None
    monthly_order_range: str = "unknown"
    monthly_order_evidence_type: str = "unknown"
    sales_status: SalesStatusLiteral = "new"
    next_action: str | None = None
    scoring_version: str
    icp_profile_key: str | None = None
    total_score: Decimal
    fit_score: Decimal = Decimal("0.00")
    intent_score: Decimal = Decimal("0.00")
    confidence_score: Decimal = Decimal("0.00")
    lead_type: LeadTypeLiteral = "unknown"
    sales_recommendation: str | None = None
    estimated_monthly_parcels: int | None = None
    estimated_monthly_revenue_eur: Decimal | None = None
    revenue_potential_score: Decimal = Decimal("0.00")
    previous_score: Decimal | None = None
    score_delta: Decimal | None = None
    tier: LeadTier
    previous_tier: LeadTier | None = None
    promoted_to_tier_a: bool = False
    is_qualified_lead: bool
    dimension_scores: dict[str, float] = Field(default_factory=dict)
    disqualification_reasons: list[str] = Field(default_factory=list)
    scored_at: datetime


class LeadListResponse(BaseModel):
    items: list[LeadListItemRead]
    total: int
    limit: int
    offset: int


class ManualProfileOverridesInput(BaseModel):
    fulfillment_status: Literal["self_fulfilled", "3pl", "mixed", "unknown"] | None = None
    daily_parcel_volume: int | None = Field(default=None, ge=0, le=100_000)
    parcel_volume_range: Literal["0-10", "10-25", "25-50", "50-100", "100+", "unknown"] | None = (
        None
    )
    estimated_monthly_orders: int | None = Field(default=None, ge=0, le=1_000_000)
    monthly_order_range: Literal[
        "under_500", "500_1500", "1500_4000", "4000_plus", "unknown"
    ] | None = None
    estimated_sku_count: int | None = Field(default=None, ge=0, le=100_000)
    warehouse_type: Literal["home", "own_warehouse", "external", "unknown"] | None = None
    return_process: Literal["inhouse", "external", "unknown"] | None = None
    detected_platform: str | None = Field(default=None, max_length=64)
    postal_code: str | None = Field(default=None, max_length=12)
    city: str | None = Field(default=None, max_length=120)
    legal_name: str | None = Field(default=None, max_length=240)
    estimated_sku_bucket: str | None = Field(default=None, max_length=32)


class LeadQualificationUpdate(BaseModel):
    sales_status: SalesStatusLiteral | None = None
    next_action: str | None = Field(default=None, max_length=500)
    internal_notes: str | None = Field(default=None, max_length=5000)
    overrides: ManualProfileOverridesInput | None = None
    rescore: bool = True


class LeadQualificationResponse(BaseModel):
    web_entity_public_id: uuid.UUID
    sales_status: SalesStatusLiteral
    next_action: str | None = None
    internal_notes: str | None = None
    manual_overrides: dict[str, object] = Field(default_factory=dict)
    score: LeadScoreRead | None = None
