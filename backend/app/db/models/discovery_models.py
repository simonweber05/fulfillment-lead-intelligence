from datetime import datetime, timedelta
from decimal import Decimal
import uuid

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    Interval,
    Numeric,
    SmallInteger,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import ENUM, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

discovery_run_status_enum = ENUM(
    "created",
    "running",
    "completed",
    "partial",
    "failed",
    "cancelled",
    name="discovery_run_status",
    schema="registry",
    create_type=False,
)


class DiscoveryQuery(Base):
    __tablename__ = "discovery_queries"
    __table_args__ = {"schema": "registry"}

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
        server_default=text("gen_random_uuid()"),
    )
    provider_id: Mapped[int] = mapped_column(
        SmallInteger,
        ForeignKey("registry.discovery_providers.id"),
        nullable=False,
    )
    query_text: Mapped[str] = mapped_column(Text, nullable=False)
    query_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    category: Mapped[str | None] = mapped_column(Text)
    region: Mapped[str | None] = mapped_column(Text)
    country_code: Mapped[str | None] = mapped_column(String(2))
    language_code: Mapped[str | None] = mapped_column(String(10))
    location_parameter: Mapped[str | None] = mapped_column(Text)
    search_engine: Mapped[str | None] = mapped_column(String(50))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    priority: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=50)
    run_interval: Mapped[timedelta | None] = mapped_column(Interval)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    total_runs: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_results: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    total_domains: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    total_new_domains: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    total_shops: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    total_qualified_leads: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    total_cost: Mapped[Decimal] = mapped_column(
        Numeric(14, 6),
        nullable=False,
        default=Decimal("0.000000"),
    )
    cost_currency: Mapped[str] = mapped_column(String(3), nullable=False, default="EUR")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class DiscoveryRun(Base):
    __tablename__ = "discovery_runs"
    __table_args__ = {"schema": "registry"}

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
        server_default=text("gen_random_uuid()"),
    )
    provider_id: Mapped[int] = mapped_column(
        SmallInteger,
        ForeignKey("registry.discovery_providers.id"),
        nullable=False,
    )
    query_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("registry.discovery_queries.id"),
    )
    status: Mapped[str] = mapped_column(
        discovery_run_status_enum,
        nullable=False,
        default="created",
    )
    external_task_id: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    results_received: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    urls_received: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    unique_domains_found: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    new_domains_created: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    request_cost: Mapped[Decimal] = mapped_column(
        Numeric(12, 6),
        nullable=False,
        default=Decimal("0.000000"),
    )
    cost_currency: Mapped[str] = mapped_column(String(3), nullable=False, default="EUR")
    request_parameters: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    error_details: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)