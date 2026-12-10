from datetime import datetime, timezone
from typing import Literal
import uuid

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.db.models.intelligence_models import IcpProfile

MonthlyOrderBracket = Literal["under_500", "500_1500", "1500_4000", "4000_plus"]

DEFAULT_ICP_PROFILE_KEY = "weber_simon_smb_v1"
DEFAULT_ICP_DISPLAY_NAME = "Weber-Simon Fulfillment SMB v1"
DEFAULT_ICP_DESCRIPTION = (
    "Zielkundenprofil fokussiert auf monatliche Bestellungen (wählbare Korridore) "
    "und 20–500 unterschiedliche SKUs in der Region Speyer / Rhein-Neckar."
)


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
            raise ValueError("Schwellenwerte müssen absteigend sein: tier_a_min >= tier_b_min >= tier_c_min.")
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


def build_default_weber_simon_config() -> IcpProfileConfig:
    return IcpProfileConfig()


class IcpProfileNotFoundError(LookupError):
    pass


class IcpProfileConflictError(ValueError):
    pass


class IcpProfileService:
    def __init__(self, db: Session) -> None:
        self._db = db

    @staticmethod
    def _to_read(row: IcpProfile) -> IcpProfileRead:
        return IcpProfileRead(
            public_id=row.public_id,
            profile_key=row.profile_key,
            display_name=row.display_name,
            description=row.description,
            is_active=row.is_active,
            config=IcpProfileConfig.model_validate(row.config or {}),
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    def ensure_default_profile(self) -> IcpProfile:
        active = self._db.execute(
            select(IcpProfile).where(IcpProfile.is_active.is_(True)).limit(1)
        ).scalar_one_or_none()
        if active is not None:
            return active

        existing_default = self._db.execute(
            select(IcpProfile).where(IcpProfile.profile_key == DEFAULT_ICP_PROFILE_KEY)
        ).scalar_one_or_none()
        if existing_default is not None:
            existing_default.is_active = True
            self._db.flush()
            return existing_default

        now = datetime.now(timezone.utc)
        profile = IcpProfile(
            profile_key=DEFAULT_ICP_PROFILE_KEY,
            display_name=DEFAULT_ICP_DISPLAY_NAME,
            description=DEFAULT_ICP_DESCRIPTION,
            is_active=True,
            config=build_default_weber_simon_config().model_dump(mode="json"),
            created_at=now,
            updated_at=now,
        )
        self._db.add(profile)
        self._db.flush()
        self._db.refresh(profile)
        return profile

    def get_active_profile(self) -> IcpProfileRead:
        profile = self.ensure_default_profile()
        self._db.commit()
        return self._to_read(profile)

    def get_active_config(self) -> tuple[str, IcpProfileConfig]:
        profile = self.ensure_default_profile()
        return profile.profile_key, IcpProfileConfig.model_validate(profile.config or {})

    def list_profiles(self) -> list[IcpProfileRead]:
        self.ensure_default_profile()
        self._db.commit()
        rows = list(
            self._db.execute(
                select(IcpProfile).order_by(IcpProfile.is_active.desc(), IcpProfile.profile_key.asc())
            )
            .scalars()
            .all()
        )
        return [self._to_read(r) for r in rows]

    def get_profile_by_key(self, profile_key: str) -> IcpProfileRead:
        self.ensure_default_profile()
        row = self._db.execute(
            select(IcpProfile).where(IcpProfile.profile_key == profile_key)
        ).scalar_one_or_none()
        if row is None:
            raise IcpProfileNotFoundError(f"ICP-Profil '{profile_key}' nicht gefunden.")
        return self._to_read(row)

    def create_profile(self, payload: IcpProfileCreate) -> IcpProfileRead:
        existing = self._db.execute(
            select(IcpProfile).where(IcpProfile.profile_key == payload.profile_key)
        ).scalar_one_or_none()
        if existing is not None:
            raise IcpProfileConflictError(
                f"ICP-Profil '{payload.profile_key}' existiert bereits."
            )

        now = datetime.now(timezone.utc)
        try:
            if payload.is_active:
                self._db.execute(
                    update(IcpProfile)
                    .where(IcpProfile.is_active.is_(True))
                    .values(is_active=False)
                )
            row = IcpProfile(
                profile_key=payload.profile_key,
                display_name=payload.display_name,
                description=payload.description,
                is_active=payload.is_active,
                config=payload.config.model_dump(mode="json"),
                created_at=now,
                updated_at=now,
            )
            self._db.add(row)
            self._db.commit()
            self._db.refresh(row)
        except Exception:
            self._db.rollback()
            raise
        return self._to_read(row)

    def update_profile(self, profile_key: str, payload: IcpProfileUpdate) -> IcpProfileRead:
        self.ensure_default_profile()
        row = self._db.execute(
            select(IcpProfile).where(IcpProfile.profile_key == profile_key)
        ).scalar_one_or_none()
        if row is None:
            raise IcpProfileNotFoundError(f"ICP-Profil '{profile_key}' nicht gefunden.")

        try:
            if payload.display_name is not None:
                row.display_name = payload.display_name
            if payload.description is not None:
                row.description = payload.description
            if payload.config is not None:
                row.config = payload.config.model_dump(mode="json")
            row.updated_at = datetime.now(timezone.utc)
            self._db.commit()
            self._db.refresh(row)
        except Exception:
            self._db.rollback()
            raise
        return self._to_read(row)

    def activate_profile(self, profile_key: str) -> IcpProfileRead:
        self.ensure_default_profile()
        row = self._db.execute(
            select(IcpProfile).where(IcpProfile.profile_key == profile_key)
        ).scalar_one_or_none()
        if row is None:
            raise IcpProfileNotFoundError(f"ICP-Profil '{profile_key}' nicht gefunden.")

        try:
            self._db.execute(
                update(IcpProfile)
                .where(IcpProfile.is_active.is_(True), IcpProfile.id != row.id)
                .values(is_active=False)
            )
            row.is_active = True
            row.updated_at = datetime.now(timezone.utc)
            self._db.commit()
            self._db.refresh(row)
        except Exception:
            self._db.rollback()
            raise
        return self._to_read(row)
