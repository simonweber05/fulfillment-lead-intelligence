from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import uuid

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models.intelligence_models import PricingConfig

DEFAULT_PRICING_CONFIG_KEY = "weber_simon_standard_v1"
DEFAULT_PRICING_DISPLAY_NAME = "Weber-Simon Standard-Preismodell"

RANGE_MIDPOINTS: dict[str, int] = {
    "0-10": 5,
    "10-25": 17,
    "25-50": 35,
    "50-100": 75,
    "100+": 120,
}


class PricingConfigRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    public_id: uuid.UUID
    config_key: str
    display_name: str
    is_active: bool
    working_days_per_month: int
    pick_pack_fee_eur: Decimal
    monthly_storage_fee_eur: Decimal
    monthly_base_fee_eur: Decimal
    target_monthly_revenue_eur: Decimal
    updated_at: datetime


class PricingConfigUpdate(BaseModel):
    display_name: str | None = Field(default=None, min_length=2, max_length=200)
    working_days_per_month: int | None = Field(default=None, ge=1, le=31)
    pick_pack_fee_eur: Decimal | None = Field(default=None, ge=Decimal("0.00"), le=Decimal("999.99"))
    monthly_storage_fee_eur: Decimal | None = Field(
        default=None, ge=Decimal("0.00"), le=Decimal("99999.99")
    )
    monthly_base_fee_eur: Decimal | None = Field(
        default=None, ge=Decimal("0.00"), le=Decimal("99999.99")
    )
    target_monthly_revenue_eur: Decimal | None = Field(
        default=None, gt=Decimal("0.00"), le=Decimal("999999.99")
    )


@dataclass(frozen=True)
class RevenueEstimate:
    estimated_monthly_parcels: int | None
    estimated_monthly_revenue_eur: Decimal | None
    revenue_potential_score: Decimal
    breakdown: dict[str, object]


def calculate_revenue_potential(
    *,
    daily_parcel_volume: int | None,
    parcel_volume_range: str,
    working_days_per_month: int = 22,
    pick_pack_fee_eur: Decimal = Decimal("2.50"),
    monthly_storage_fee_eur: Decimal = Decimal("30.00"),
    monthly_base_fee_eur: Decimal = Decimal("0.00"),
    target_monthly_revenue_eur: Decimal = Decimal("2500.00"),
) -> RevenueEstimate:
    """
    Berechnet das geschätzte monatliche Serviceumsatz-Potenzial (ohne Porto/Zusatzleistungen)
    sowie einen normierten Revenue-Potential-Score (0–100).
    Fehlen belastbare Volumendaten, wird kein Umsatz erfunden (None / 0.00).
    """
    effective_daily: int | None = None
    volume_source: str = "unknown"

    if daily_parcel_volume is not None and daily_parcel_volume > 0:
        effective_daily = int(daily_parcel_volume)
        volume_source = "daily_parcel_volume"
    elif parcel_volume_range in RANGE_MIDPOINTS:
        effective_daily = RANGE_MIDPOINTS[parcel_volume_range]
        volume_source = f"range_midpoint:{parcel_volume_range}"

    if effective_daily is None:
        return RevenueEstimate(
            estimated_monthly_parcels=None,
            estimated_monthly_revenue_eur=None,
            revenue_potential_score=Decimal("0.00"),
            breakdown={
                "status": "insufficient_volume_data",
                "note": "Kein Versandvolumen bekannt – Umsatzpotenzial erst nach Qualifizierung berechenbar.",
            },
        )

    monthly_parcels = effective_daily * working_days_per_month
    pick_pack_total = (Decimal(monthly_parcels) * pick_pack_fee_eur).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    monthly_revenue = (
        pick_pack_total + monthly_storage_fee_eur + monthly_base_fee_eur
    ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    if target_monthly_revenue_eur > Decimal("0.00"):
        raw_score = (monthly_revenue / target_monthly_revenue_eur) * Decimal("100.00")
        revenue_score = min(Decimal("100.00"), max(Decimal("0.00"), raw_score)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    else:
        revenue_score = Decimal("0.00")

    return RevenueEstimate(
        estimated_monthly_parcels=monthly_parcels,
        estimated_monthly_revenue_eur=monthly_revenue,
        revenue_potential_score=revenue_score,
        breakdown={
            "status": "calculated",
            "volume_source": volume_source,
            "daily_parcels": effective_daily,
            "working_days_per_month": working_days_per_month,
            "monthly_parcels": monthly_parcels,
            "pick_pack_fee_eur": float(pick_pack_fee_eur),
            "pick_pack_total_eur": float(pick_pack_total),
            "monthly_storage_fee_eur": float(monthly_storage_fee_eur),
            "monthly_base_fee_eur": float(monthly_base_fee_eur),
            "estimated_monthly_revenue_eur": float(monthly_revenue),
            "note": "Modellrechnung ohne Porto und Zusatzleistungen.",
        },
    )


class PricingConfigService:
    def __init__(self, db: Session) -> None:
        self._db = db

    def ensure_active_config(self) -> PricingConfig:
        active = self._db.execute(
            select(PricingConfig).where(PricingConfig.is_active.is_(True)).limit(1)
        ).scalar_one_or_none()
        if active is not None:
            return active

        existing = self._db.execute(
            select(PricingConfig).where(PricingConfig.config_key == DEFAULT_PRICING_CONFIG_KEY)
        ).scalar_one_or_none()
        if existing is not None:
            existing.is_active = True
            self._db.flush()
            return existing

        now = datetime.now(timezone.utc)
        cfg = PricingConfig(
            config_key=DEFAULT_PRICING_CONFIG_KEY,
            display_name=DEFAULT_PRICING_DISPLAY_NAME,
            is_active=True,
            working_days_per_month=22,
            pick_pack_fee_eur=Decimal("2.50"),
            monthly_storage_fee_eur=Decimal("30.00"),
            monthly_base_fee_eur=Decimal("0.00"),
            target_monthly_revenue_eur=Decimal("2500.00"),
            created_at=now,
            updated_at=now,
        )
        self._db.add(cfg)
        self._db.flush()
        self._db.refresh(cfg)
        return cfg

    def get_active_config(self) -> PricingConfigRead:
        cfg = self.ensure_active_config()
        self._db.commit()
        return PricingConfigRead.model_validate(cfg)

    def update_active_config(self, payload: PricingConfigUpdate) -> PricingConfigRead:
        cfg = self.ensure_active_config()
        try:
            if payload.display_name is not None:
                cfg.display_name = payload.display_name
            if payload.working_days_per_month is not None:
                cfg.working_days_per_month = payload.working_days_per_month
            if payload.pick_pack_fee_eur is not None:
                cfg.pick_pack_fee_eur = payload.pick_pack_fee_eur
            if payload.monthly_storage_fee_eur is not None:
                cfg.monthly_storage_fee_eur = payload.monthly_storage_fee_eur
            if payload.monthly_base_fee_eur is not None:
                cfg.monthly_base_fee_eur = payload.monthly_base_fee_eur
            if payload.target_monthly_revenue_eur is not None:
                cfg.target_monthly_revenue_eur = payload.target_monthly_revenue_eur
            cfg.updated_at = datetime.now(timezone.utc)
            self._db.commit()
            self._db.refresh(cfg)
        except Exception:
            self._db.rollback()
            raise
        return PricingConfigRead.model_validate(cfg)
