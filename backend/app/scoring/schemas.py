from datetime import datetime
from decimal import Decimal
from typing import Literal
import uuid

from pydantic import BaseModel, ConfigDict, Field

LeadTier = Literal["A", "B", "C", "D", "disqualified"]
LeadTypeLiteral = Literal["new_fulfillment", "fulfillment_switch", "unknown"]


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
    shipping_carriers: list[str] = Field(default_factory=list)
    fulfillment_status: str = "unknown"
    parcel_volume_range: str = "unknown"
    scoring_version: str
    icp_profile_key: str | None = None
    total_score: Decimal
    fit_score: Decimal = Decimal("0.00")
    intent_score: Decimal = Decimal("0.00")
    confidence_score: Decimal = Decimal("0.00")
    lead_type: LeadTypeLiteral = "unknown"
    sales_recommendation: str | None = None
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
