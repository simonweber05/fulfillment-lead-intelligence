from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

SCORING_VERSION = "icp_v2"

LeadType = Literal["new_fulfillment", "fulfillment_switch", "unknown"]


@dataclass(frozen=True)
class ScoringInput:
    domain_lifecycle_status: str
    has_active_exclusion: bool
    is_ecommerce_shop: bool
    shop_confidence: Decimal
    detected_platform: str | None
    is_german_relevant: bool
    legal_form: str | None
    vat_id: str | None
    registration_number: str | None
    postal_code: str | None
    city: str | None
    contact_emails: list[str] = field(default_factory=list)
    contact_phones: list[str] = field(default_factory=list)
    decision_makers: list[dict[str, str]] = field(default_factory=list)
    shipping_carriers: list[str] = field(default_factory=list)
    fulfillment_signals: dict[str, object] = field(default_factory=dict)
    fulfillment_status: str = "unknown"
    fulfillment_status_evidence_type: str = "unknown"
    daily_parcel_volume: int | None = None
    parcel_volume_range: str = "unknown"
    parcel_volume_evidence_type: str = "unknown"
    estimated_monthly_orders: int | None = None
    monthly_order_range: str = "unknown"
    monthly_order_evidence_type: str = "unknown"
    estimated_sku_count: int | None = None
    sku_count_evidence_type: str = "unknown"
    warehouse_type: str = "unknown"
    return_process: str = "unknown"
    marketplaces: list[str] = field(default_factory=list)
    growth_signals: list[dict[str, str]] = field(default_factory=list)
    estimated_sku_bucket: str = "unknown"


@dataclass(frozen=True)
class ScoreReason:
    dimension: str
    code: str
    points: float
    reason: str

    def to_dict(self) -> dict[str, object]:
        return {
            "dimension": self.dimension,
            "code": self.code,
            "points": self.points,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class ScoringResult:
    scoring_version: str
    total_score: Decimal
    fit_score: Decimal
    intent_score: Decimal
    confidence_score: Decimal
    tier: str
    is_qualified_lead: bool
    lead_type: LeadType
    sales_recommendation: str
    disqualification_reasons: list[str]
    dimension_scores: dict[str, float]
    score_reasons: list[ScoreReason]
