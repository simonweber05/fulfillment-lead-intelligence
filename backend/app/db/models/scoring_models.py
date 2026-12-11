from datetime import datetime
from decimal import Decimal
import uuid

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import ENUM, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.db.models.extraction_models import EntityProfile

lead_tier_enum = ENUM(
    "A",
    "B",
    "C",
    "D",
    "disqualified",
    name="lead_tier",
    schema="intelligence",
    create_type=False,
)


class LeadScore(Base):
    __tablename__ = "lead_scores"
    __table_args__ = {"schema": "intelligence"}

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
        server_default=text("gen_random_uuid()"),
    )
    domain_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("registry.domains.id", ondelete="CASCADE"),
        nullable=False,
    )
    web_entity_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("registry.web_entities.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    entity_profile_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("intelligence.entity_profiles.id", ondelete="CASCADE"),
        nullable=False,
    )
    scoring_version: Mapped[str] = mapped_column(String(32), nullable=False, default="icp_v2")
    icp_profile_key: Mapped[str | None] = mapped_column(String(64))
    total_score: Mapped[Decimal] = mapped_column(
        Numeric(5, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    fit_score: Mapped[Decimal] = mapped_column(
        Numeric(5, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    intent_score: Mapped[Decimal] = mapped_column(
        Numeric(5, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    confidence_score: Mapped[Decimal] = mapped_column(
        Numeric(5, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    lead_type: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    sales_recommendation: Mapped[str | None] = mapped_column(Text)
    estimated_monthly_parcels: Mapped[int | None] = mapped_column(Integer)
    estimated_monthly_revenue_eur: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    revenue_potential_score: Mapped[Decimal] = mapped_column(
        Numeric(5, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    revenue_calculation_breakdown: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict
    )
    previous_score: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    score_delta: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    tier: Mapped[str] = mapped_column(lead_tier_enum, nullable=False)
    previous_tier: Mapped[str | None] = mapped_column(lead_tier_enum)
    promoted_to_tier_a: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_qualified_lead: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    disqualification_reasons: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    dimension_scores: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    score_reasons: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    scored_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    profile: Mapped[EntityProfile] = relationship()


class IcpProfile(Base):
    __tablename__ = "icp_profiles"
    __table_args__ = {"schema": "intelligence"}

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
        server_default=text("gen_random_uuid()"),
    )
    profile_key: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    config: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PricingConfig(Base):
    __tablename__ = "pricing_configs"
    __table_args__ = {"schema": "intelligence"}

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
        server_default=text("gen_random_uuid()"),
    )
    config_key: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    working_days_per_month: Mapped[int] = mapped_column(Integer, nullable=False, default=22)
    pick_pack_fee_eur: Mapped[Decimal] = mapped_column(
        Numeric(8, 2), nullable=False, default=Decimal("2.50")
    )
    monthly_storage_fee_eur: Mapped[Decimal] = mapped_column(
        Numeric(10, 2), nullable=False, default=Decimal("30.00")
    )
    monthly_base_fee_eur: Mapped[Decimal] = mapped_column(
        Numeric(10, 2), nullable=False, default=Decimal("0.00")
    )
    target_monthly_revenue_eur: Mapped[Decimal] = mapped_column(
        Numeric(10, 2), nullable=False, default=Decimal("2500.00")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
