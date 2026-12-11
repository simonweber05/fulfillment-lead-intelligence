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

signal_category_enum = ENUM(
    "shop_detection",
    "platform",
    "company_identity",
    "contact",
    "address",
    "shipping_carrier",
    "fulfillment_indicator",
    "catalog_scale",
    "marketplace",
    "growth_signal",
    name="signal_category",
    schema="intelligence",
    create_type=False,
)


class EntityProfile(Base):
    __tablename__ = "entity_profiles"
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
    latest_crawl_run_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("crawler.crawl_runs.id", ondelete="SET NULL"),
    )
    is_ecommerce_shop: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    shop_confidence: Mapped[Decimal] = mapped_column(
        Numeric(4, 3),
        nullable=False,
        default=Decimal("0.000"),
    )
    detected_platform: Mapped[str | None] = mapped_column(String(64))
    platform_confidence: Mapped[Decimal] = mapped_column(
        Numeric(4, 3),
        nullable=False,
        default=Decimal("0.000"),
    )
    is_german_relevant: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    legal_name: Mapped[str | None] = mapped_column(Text)
    legal_form: Mapped[str | None] = mapped_column(String(64))
    vat_id: Mapped[str | None] = mapped_column(String(32))
    registration_court: Mapped[str | None] = mapped_column(Text)
    registration_number: Mapped[str | None] = mapped_column(String(64))
    contact_emails: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    contact_phones: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    decision_makers: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    street_address: Mapped[str | None] = mapped_column(Text)
    postal_code: Mapped[str | None] = mapped_column(String(12))
    city: Mapped[str | None] = mapped_column(Text)
    country_code: Mapped[str | None] = mapped_column(String(2))
    shipping_carriers: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    fulfillment_signals: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    fulfillment_status: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    fulfillment_status_evidence_type: Mapped[str] = mapped_column(
        String(16), nullable=False, default="unknown"
    )
    daily_parcel_volume: Mapped[int | None] = mapped_column(Integer)
    parcel_volume_range: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    parcel_volume_evidence_type: Mapped[str] = mapped_column(
        String(16), nullable=False, default="unknown"
    )
    warehouse_type: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    return_process: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    marketplaces: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    growth_signals: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    estimated_sku_bucket: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    estimated_sku_count: Mapped[int | None] = mapped_column(Integer)
    sku_count_evidence_type: Mapped[str] = mapped_column(
        String(16), nullable=False, default="unknown"
    )
    estimated_monthly_orders: Mapped[int | None] = mapped_column(Integer)
    monthly_order_range: Mapped[str] = mapped_column(
        String(32), nullable=False, default="unknown"
    )
    monthly_order_evidence_type: Mapped[str] = mapped_column(
        String(16), nullable=False, default="unknown"
    )
    manual_overrides: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    sales_status: Mapped[str] = mapped_column(String(32), nullable=False, default="new")
    next_action: Mapped[str | None] = mapped_column(Text)
    internal_notes: Mapped[str | None] = mapped_column(Text)
    sales_status_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    extracted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    evidences: Mapped[list["ExtractionEvidence"]] = relationship(
        back_populates="profile",
        cascade="all, delete-orphan",
        order_by="ExtractionEvidence.id",
    )


class ExtractionEvidence(Base):
    __tablename__ = "extraction_evidences"
    __table_args__ = {"schema": "intelligence"}

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
        server_default=text("gen_random_uuid()"),
    )
    entity_profile_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("intelligence.entity_profiles.id", ondelete="CASCADE"),
        nullable=False,
    )
    web_entity_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("registry.web_entities.id", ondelete="CASCADE"),
        nullable=False,
    )
    crawl_run_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("crawler.crawl_runs.id", ondelete="SET NULL"),
    )
    fetched_page_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("crawler.fetched_pages.id", ondelete="SET NULL"),
    )
    signal_category: Mapped[str] = mapped_column(signal_category_enum, nullable=False)
    signal_key: Mapped[str] = mapped_column(String(80), nullable=False)
    signal_value: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_type: Mapped[str] = mapped_column(String(16), nullable=False, default="verified")
    confidence: Mapped[Decimal] = mapped_column(
        Numeric(4, 3),
        nullable=False,
        default=Decimal("0.500"),
    )
    source_url: Mapped[str] = mapped_column(Text, nullable=False)
    page_category: Mapped[str] = mapped_column(String(32), nullable=False)
    evidence_snippet: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    profile: Mapped["EntityProfile"] = relationship(back_populates="evidences")
