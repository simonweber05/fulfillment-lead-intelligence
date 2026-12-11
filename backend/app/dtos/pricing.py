from datetime import datetime
from decimal import Decimal
import uuid

from pydantic import BaseModel, ConfigDict, Field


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
    pick_pack_fee_eur: Decimal | None = Field(
        default=None, ge=Decimal("0.00"), le=Decimal("999.99")
    )
    monthly_storage_fee_eur: Decimal | None = Field(
        default=None, ge=Decimal("0.00"), le=Decimal("99999.99")
    )
    monthly_base_fee_eur: Decimal | None = Field(
        default=None, ge=Decimal("0.00"), le=Decimal("99999.99")
    )
    target_monthly_revenue_eur: Decimal | None = Field(
        default=None, gt=Decimal("0.00"), le=Decimal("999999.99")
    )
