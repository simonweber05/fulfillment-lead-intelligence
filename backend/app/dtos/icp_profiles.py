from datetime import datetime
from typing import Literal
import uuid

from pydantic import BaseModel, ConfigDict, Field, model_validator

MonthlyOrderBracket = Literal["under_500", "500_1500", "1500_4000", "4000_plus"]


class FitWeightsConfig(BaseModel):
    outsourcing_potential: float = Field(default=20.0, ge=0.0, le=100.0)
    shipping_volume: float = Field(default=35.0, ge=0.0, le=100.0)
    product_storage_fit: float = Field(default=25.0, ge=0.0, le=100.0)
    geographic_fit: float = Field(default=10.0, ge=0.0, le=100.0)
    growth_potential: float = Field(default=5.0, ge=0.0, le=100.0)
    decision_maker_reachability: float = Field(default=5.0, ge=0.0, le=100.0)

    @model_validator(mode="after")
    def validate_total_fit_weight(self) -> "FitWeightsConfig":
        total = (
            self.outsourcing_potential
            + self.shipping_volume
            + self.product_storage_fit
            + self.geographic_fit
            + self.growth_potential
            + self.decision_maker_reachability
        )
        if abs(total - 100.0) > 0.01:
            raise ValueError(
                f"Die Summe der Fit-Gewichte muss 100.0 ergeben (aktuell: {total:.2f})."
            )
        return self


class DimensionWeightsConfig(BaseModel):
    """Legacy icp_v1 Kompatibilitätsstruktur für bestehende JSONB-Profile (Migration 0009)."""

    shop_fit: float = Field(default=25.0, ge=0.0, le=100.0)
    platform_fit: float = Field(default=20.0, ge=0.0, le=100.0)
    geo_legal_fit: float = Field(default=20.0, ge=0.0, le=100.0)
    fulfillment_need: float = Field(default=25.0, ge=0.0, le=100.0)
    reachability_data_quality: float = Field(default=10.0, ge=0.0, le=100.0)

    @model_validator(mode="after")
    def validate_total_weight(self) -> "DimensionWeightsConfig":
        total = (
            self.shop_fit
            + self.platform_fit
            + self.geo_legal_fit
            + self.fulfillment_need
            + self.reachability_data_quality
        )
        if abs(total - 100.0) > 0.01:
            raise ValueError(
                f"Die Summe der Dimensionsgewichte muss 100.0 ergeben (aktuell: {total:.2f})."
            )
        return self


class TierThresholdsConfig(BaseModel):
    tier_a_min: float = Field(default=75.0, ge=0.0, le=100.0)
    tier_b_min: float = Field(default=60.0, ge=0.0, le=100.0)
    tier_c_min: float = Field(default=40.0, ge=0.0, le=100.0)

    @model_validator(mode="after")
    def validate_order(self) -> "TierThresholdsConfig":
        if not (self.tier_a_min >= self.tier_b_min >= self.tier_c_min):
            raise ValueError(
                "Schwellenwerte müssen absteigend sein: tier_a_min >= tier_b_min >= tier_c_min."
            )
        return self


class IcpProfileConfig(BaseModel):
    target_segment: str = (
        "Kleine und mittlere E-Commerce-Shops (inhabergeführt / kleine Teams)"
    )
    target_region_label: str = "Speyer, Rhein-Neckar und Umgebung"
    regional_postal_prefixes: list[str] = Field(
        default_factory=lambda: ["60", "61", "63", "64", "65", "67", "68", "69", "76"]
    )
    core_wms_platforms: list[str] = Field(
        default_factory=lambda: ["shopify", "woocommerce", "shopware", "jtl_shop"]
    )
    secondary_platforms: list[str] = Field(
        default_factory=lambda: ["magento", "oxid", "prestashop"]
    )
    target_sku_buckets: list[str] = Field(
        default_factory=lambda: ["small_26_250", "medium_251_2500"]
    )
    min_sku_count: int = Field(default=20, ge=1)
    max_sku_count: int = Field(default=500, ge=1)
    target_monthly_order_brackets: list[MonthlyOrderBracket] = Field(
        default_factory=lambda: ["500_1500", "1500_4000"]
    )
    min_monthly_revenue_eur: float = Field(default=1000.0, ge=0.0)
    target_monthly_revenue_eur: float = Field(default=2500.0, gt=0.0)
    working_days_per_month: int = Field(default=22, ge=1, le=31)
    pick_pack_fee_eur: float = Field(default=2.50, ge=0.0)
    monthly_storage_fee_eur: float = Field(default=30.00, ge=0.0)
    monthly_base_fee_eur: float = Field(default=0.00, ge=0.0)
    target_parcel_volume_ranges: list[str] = Field(
        default_factory=lambda: ["10-25", "25-50", "50-100"]
    )
    min_daily_parcels: int = Field(default=10, ge=0)
    max_daily_parcels: int = Field(default=100, ge=1)
    preferred_fulfillment_statuses: list[str] = Field(
        default_factory=lambda: ["self_fulfilled", "mixed"]
    )
    require_german_relevance: bool = True
    require_ecommerce_shop: bool = True
    dimension_weights: DimensionWeightsConfig = Field(
        default_factory=DimensionWeightsConfig
    )
    fit_weights: FitWeightsConfig = Field(default_factory=FitWeightsConfig)
    tier_thresholds: TierThresholdsConfig = Field(default_factory=TierThresholdsConfig)

    @model_validator(mode="after")
    def validate_parcel_bounds(self) -> "IcpProfileConfig":
        if self.max_daily_parcels < self.min_daily_parcels:
            raise ValueError("max_daily_parcels muss >= min_daily_parcels sein.")
        if self.max_sku_count < self.min_sku_count:
            raise ValueError("max_sku_count muss >= min_sku_count sein.")
        return self


class IcpProfileRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    public_id: uuid.UUID
    profile_key: str
    display_name: str
    description: str | None = None
    is_active: bool
    config: IcpProfileConfig
    created_at: datetime
    updated_at: datetime


class IcpProfileCreate(BaseModel):
    profile_key: str = Field(min_length=2, max_length=64, pattern=r"^[a-z0-9][a-z0-9_-]*$")
    display_name: str = Field(min_length=2, max_length=200)
    description: str | None = None
    is_active: bool = False
    config: IcpProfileConfig = Field(default_factory=IcpProfileConfig)


class IcpProfileUpdate(BaseModel):
    display_name: str | None = Field(default=None, min_length=2, max_length=200)
    description: str | None = None
    config: IcpProfileConfig | None = None
