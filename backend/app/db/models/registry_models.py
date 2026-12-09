from datetime import datetime
import uuid

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    SmallInteger,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import CITEXT, ENUM, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

domain_lifecycle_enum = ENUM(
    "discovered",
    "queued",
    "analyzing",
    "active",
    "inactive",
    "unreachable",
    "parked",
    "redirected",
    "excluded",
    "blocked",
    "error",
    name="domain_lifecycle_status",
    schema="registry",
    create_type=False,
)

domain_analysis_enum = ENUM(
    "not_analyzed",
    "queued",
    "running",
    "completed",
    "partial",
    "failed",
    name="domain_analysis_status",
    schema="registry",
    create_type=False,
)

web_entity_type_enum = ENUM(
    "standalone_site",
    "hosted_shop",
    name="web_entity_type",
    schema="registry",
    create_type=False,
)

exclusion_scope_enum = ENUM(
    "analysis",
    "monitoring",
    "sales",
    "all",
    name="exclusion_scope",
    schema="registry",
    create_type=False,
)


class DiscoveryProvider(Base):
    __tablename__ = "discovery_providers"
    __table_args__ = {"schema": "registry"}

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    public_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
        server_default=text("gen_random_uuid()"),
    )
    code: Mapped[str] = mapped_column(CITEXT, nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False)


class Domain(Base):
    __tablename__ = "domains"
    __table_args__ = {"schema": "registry"}

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
        server_default=text("gen_random_uuid()"),
    )
    registrable_domain: Mapped[str] = mapped_column(CITEXT, nullable=False, unique=True)
    ascii_domain: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    unicode_domain: Mapped[str | None] = mapped_column(Text)
    top_level_domain: Mapped[str] = mapped_column(CITEXT, nullable=False)
    country_code: Mapped[str | None] = mapped_column(String(2))
    preferred_scheme: Mapped[str | None] = mapped_column(String(5))
    canonical_host: Mapped[str | None] = mapped_column(CITEXT)
    canonical_url: Mapped[str | None] = mapped_column(Text)
    lifecycle_status: Mapped[str] = mapped_column(domain_lifecycle_enum, nullable=False)
    analysis_status: Mapped[str] = mapped_column(domain_analysis_enum, nullable=False)
    is_reachable: Mapped[bool | None] = mapped_column(Boolean)
    is_shop: Mapped[bool | None] = mapped_column(Boolean)
    is_german_relevant: Mapped[bool | None] = mapped_column(Boolean)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    discovery_count: Mapped[int] = mapped_column(Integer, nullable=False)
    analysis_count: Mapped[int] = mapped_column(Integer, nullable=False)
    priority: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    excluded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    exclusion_reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    web_entities: Mapped[list["WebEntity"]] = relationship(
        back_populates="domain",
        order_by="WebEntity.id",
    )
    exclusions: Mapped[list["DomainExclusion"]] = relationship(
        back_populates="domain",
        order_by="DomainExclusion.created_at.desc()",
    )


class WebEntity(Base):
    __tablename__ = "web_entities"
    __table_args__ = {"schema": "registry"}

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
    entity_key: Mapped[str] = mapped_column(CITEXT, nullable=False, unique=True)
    canonical_host: Mapped[str] = mapped_column(CITEXT, nullable=False)
    entity_type: Mapped[str] = mapped_column(web_entity_type_enum, nullable=False)
    platform: Mapped[str | None] = mapped_column(String(50))
    platform_tenant_id: Mapped[str | None] = mapped_column(Text)
    preferred_scheme: Mapped[str | None] = mapped_column(String(5))
    canonical_url: Mapped[str] = mapped_column(Text, nullable=False)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    discovery_count: Mapped[int] = mapped_column(Integer, nullable=False)

    domain: Mapped["Domain"] = relationship(back_populates="web_entities")


class DomainUrl(Base):
    __tablename__ = "domain_urls"
    __table_args__ = {"schema": "registry"}

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    domain_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("registry.domains.id", ondelete="CASCADE"),
        nullable=False,
    )
    web_entity_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("registry.web_entities.id", ondelete="SET NULL"),
    )
    url: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_url: Mapped[str] = mapped_column(Text, nullable=False)
    url_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    host: Mapped[str] = mapped_column(CITEXT, nullable=False)
    path: Mapped[str | None] = mapped_column(Text)
    query_string: Mapped[str | None] = mapped_column(Text)
    is_canonical: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_homepage: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class DomainDiscovery(Base):
    __tablename__ = "domain_discoveries"
    __table_args__ = {"schema": "registry"}

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    domain_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("registry.domains.id", ondelete="CASCADE"),
        nullable=False,
    )
    web_entity_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("registry.web_entities.id", ondelete="SET NULL"),
    )
    domain_url_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("registry.domain_urls.id", ondelete="SET NULL"),
    )
    discovery_run_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("registry.discovery_runs.id", ondelete="SET NULL"),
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
    result_position: Mapped[int | None] = mapped_column(Integer)
    result_page: Mapped[int | None] = mapped_column(Integer)
    result_title: Mapped[str | None] = mapped_column(Text)
    result_snippet: Mapped[str | None] = mapped_column(Text)
    source_reference: Mapped[str | None] = mapped_column(Text)
    source_metadata: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    discovered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class DomainExclusion(Base):
    __tablename__ = "domain_exclusions"
    __table_args__ = {"schema": "registry"}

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
    scope: Mapped[str] = mapped_column(exclusion_scope_enum, nullable=False)
    reason_code: Mapped[str] = mapped_column(String(50), nullable=False)
    reason_text: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_by: Mapped[str | None] = mapped_column(Text)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    domain: Mapped["Domain"] = relationship(back_populates="exclusions")