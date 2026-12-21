from datetime import datetime
from decimal import Decimal
import hashlib
from typing import Literal
import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import CITEXT, ENUM, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

PlanTierLiteral = Literal["free", "pro", "agency"]
TenantUserRoleLiteral = Literal["owner", "member"]
CreditLedgerReasonLiteral = Literal[
    "manual_grant",
    "monthly_allowance",
    "stripe_topup",
    "stripe_subscription",
    "stripe_refund",
    "unlock_shop",
    "admin_adjustment",
]
HubSpotSyncStatusLiteral = Literal["pending", "synced", "failed"]

CREDIT_LEDGER_REASONS: tuple[str, ...] = (
    "manual_grant",
    "monthly_allowance",
    "stripe_topup",
    "stripe_subscription",
    "stripe_refund",
    "unlock_shop",
    "admin_adjustment",
)

FREE_PLAN_DAILY_LIVE_SEARCH_LIMIT = 3

plan_tier_enum = ENUM(
    "free",
    "pro",
    "agency",
    name="saas_plan_tier",
    schema="public",
    create_type=False,
)

tenant_user_role_enum = ENUM(
    "owner",
    "member",
    name="saas_user_role",
    schema="public",
    create_type=False,
)


def compute_contact_dedup_key(
    *,
    full_name: str | None,
    email: str | None,
    role: str | None = None,
) -> str:
    """
    Erzeugt einen deterministischen SHA-256-Schlüssel zur idempotenten
    Deduplizierung globaler Kontakte pro Shop.
    """
    norm_email = (email or "").strip().lower()
    norm_name = " ".join((full_name or "").strip().lower().split())
    norm_role = " ".join((role or "").strip().lower().split())
    if norm_email:
        raw = f"email:{norm_email}|name:{norm_name}"
    else:
        raw = f"name:{norm_name}|role:{norm_role}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ============================================================================
# EBENE 1: Globaler Daten-Layer (Shared Cache, mandantenübergreifend)
# ============================================================================


class GlobalShop(Base):
    __tablename__ = "global_shops"
    __table_args__ = (
        Index("ix_global_shops_country_shop_system", "country_code", "shop_system"),
        Index("ix_global_shops_dataforseo_fetched_at", "dataforseo_fetched_at"),
        Index("ix_global_shops_crawler_fetched_at", "crawler_fetched_at"),
        {"schema": "public"},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    domain: Mapped[str] = mapped_column(CITEXT, nullable=False, unique=True)
    canonical_url: Mapped[str | None] = mapped_column(Text)
    company_name: Mapped[str | None] = mapped_column(Text)
    legal_form: Mapped[str | None] = mapped_column(String(64))
    vat_id: Mapped[str | None] = mapped_column(String(32))
    country_code: Mapped[str | None] = mapped_column(String(2))
    postal_code: Mapped[str | None] = mapped_column(String(16))
    city: Mapped[str | None] = mapped_column(Text)
    shop_system: Mapped[str | None] = mapped_column(String(64))
    is_ecommerce_shop: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    tech_stack: Mapped[dict] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    fulfillment_signals: Mapped[dict] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    traffic_estimate: Mapped[int | None] = mapped_column(Integer)
    traffic_fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    raw_dataforseo_payload: Mapped[dict | None] = mapped_column(JSONB)
    dataforseo_fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    crawler_fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )

    contacts: Mapped[list["GlobalContact"]] = relationship(
        back_populates="shop",
        cascade="all, delete-orphan",
        order_by="GlobalContact.created_at.asc()",
    )


class GlobalContact(Base):
    __tablename__ = "global_contacts"
    __table_args__ = (
        UniqueConstraint("shop_id", "dedup_key", name="uq_global_contacts_shop_dedup"),
        CheckConstraint(
            "full_name IS NOT NULL OR email IS NOT NULL",
            name="has_identity",
        ),
        Index(
            "ix_global_contacts_active_shop",
            "shop_id",
            postgresql_where=text("is_opted_out = false"),
        ),
        {"schema": "public"},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    shop_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("public.global_shops.id", ondelete="CASCADE"),
        nullable=False,
    )
    dedup_key: Mapped[str] = mapped_column(String(64), nullable=False)
    full_name: Mapped[str | None] = mapped_column(Text)
    role: Mapped[str | None] = mapped_column(Text)
    email: Mapped[str | None] = mapped_column(CITEXT)
    phone: Mapped[str | None] = mapped_column(String(64))
    linkedin_url: Mapped[str | None] = mapped_column(Text)
    is_opted_out: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    opted_out_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )

    shop: Mapped["GlobalShop"] = relationship(back_populates="contacts")


class GlobalSearchCache(Base):
    """
    Geteilter 30-Tage-Cache für SERP-/Nischen-Suchanfragen, damit identische
    Keyword-Suchen verschiedener Mandanten keinen erneuten DataForSEO-Call auslösen.
    """

    __tablename__ = "global_search_cache"
    __table_args__ = (
        Index("ix_global_search_cache_expires_at", "expires_at"),
        {"schema": "public"},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    query_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    query_text: Mapped[str] = mapped_column(Text, nullable=False)
    country_code: Mapped[str] = mapped_column(
        String(2),
        nullable=False,
        default="DE",
        server_default=text("'DE'"),
    )
    language_code: Mapped[str] = mapped_column(
        String(10),
        nullable=False,
        default="de",
        server_default=text("'de'"),
    )
    depth: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=10,
        server_default=text("10"),
    )
    result_shop_ids: Mapped[list] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    results_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    dataforseo_task_id: Mapped[str | None] = mapped_column(Text)
    request_cost_usd: Mapped[Decimal] = mapped_column(
        Numeric(12, 6),
        nullable=False,
        default=Decimal("0.000000"),
        server_default=text("0"),
    )
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )


# ============================================================================
# EBENE 2: Mandanten, Nutzer & Billing (PostgreSQL RLS-geschützt)
# ============================================================================


class Tenant(Base):
    __tablename__ = "tenants"
    __table_args__ = (
        CheckConstraint("credit_balance >= 0", name="non_negative_credit_balance"),
        CheckConstraint("daily_live_search_limit >= 0", name="non_negative_live_search_limit"),
        {"schema": "public"},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    slug: Mapped[str | None] = mapped_column(CITEXT, unique=True)
    plan_tier: Mapped[str] = mapped_column(
        plan_tier_enum,
        nullable=False,
        default="free",
        server_default=text("'free'"),
    )
    credit_balance: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    daily_live_search_limit: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=FREE_PLAN_DAILY_LIVE_SEARCH_LIMIT,
        server_default=text("3"),
    )
    icp_weights: Mapped[dict] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    hubspot_token_encrypted: Mapped[str | None] = mapped_column(Text)
    stripe_customer_id: Mapped[str | None] = mapped_column(String(128), unique=True)
    stripe_subscription_id: Mapped[str | None] = mapped_column(String(128), unique=True)
    is_system_admin: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )

    users: Mapped[list["TenantUser"]] = relationship(
        back_populates="tenant",
        cascade="all, delete-orphan",
    )
    ledger_entries: Mapped[list["CreditLedgerEntry"]] = relationship(
        back_populates="tenant",
        order_by="CreditLedgerEntry.created_at.desc()",
    )


class TenantUser(Base):
    __tablename__ = "users"
    __table_args__ = (
        Index("ix_users_tenant_id", "tenant_id"),
        {"schema": "public"},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("public.tenants.id", ondelete="CASCADE"),
        nullable=False,
    )
    email: Mapped[str] = mapped_column(CITEXT, nullable=False, unique=True)
    full_name: Mapped[str | None] = mapped_column(String(160))
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    role: Mapped[str] = mapped_column(
        tenant_user_role_enum,
        nullable=False,
        default="member",
        server_default=text("'member'"),
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
    )
    failed_login_attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    password_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )

    tenant: Mapped["Tenant"] = relationship(back_populates="users")


class TenantUserSession(Base):
    __tablename__ = "tenant_user_sessions"
    __table_args__ = (
        Index("ix_tenant_user_sessions_tenant_user", "tenant_id", "user_id"),
        {"schema": "public"},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("public.tenants.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("public.users.id", ondelete="CASCADE"),
        nullable=False,
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    ip_address: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(255))
    last_used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )


class TenantPasswordResetToken(Base):
    __tablename__ = "tenant_password_reset_tokens"
    __table_args__ = (
        Index("ix_tenant_password_reset_tokens_tenant_user", "tenant_id", "user_id"),
        {"schema": "public"},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("public.tenants.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("public.users.id", ondelete="CASCADE"),
        nullable=False,
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )


class CreditLedgerEntry(Base):
    """
    Append-only Buchungsjournal (doppelte Buchführung) für Credits.
    Stripe-kompatibel (external_payment_id) und DB-seitig gegen Doppelabbuchung
    pro Shop sowie gegen nachträgliche Manipulation (UPDATE/DELETE-Trigger) geschützt.
    """

    __tablename__ = "credit_ledger"
    __table_args__ = (
        CheckConstraint("amount <> 0", name="non_zero_amount"),
        CheckConstraint(
            "reason IN ('manual_grant', 'monthly_allowance', 'stripe_topup', "
            "'stripe_subscription', 'stripe_refund', 'unlock_shop', 'admin_adjustment')",
            name="valid_reason",
        ),
        CheckConstraint(
            "(reason = 'unlock_shop' AND amount < 0 AND reference_shop_id IS NOT NULL) "
            "OR (reason <> 'unlock_shop')",
            name="unlock_requires_negative_and_shop",
        ),
        Index("ix_credit_ledger_tenant_created", "tenant_id", "created_at"),
        Index(
            "uq_credit_ledger_shop_unlock_once",
            "tenant_id",
            "reference_shop_id",
            unique=True,
            postgresql_where=text("reason = 'unlock_shop' AND amount < 0"),
        ),
        Index(
            "uq_credit_ledger_external_payment",
            "external_payment_id",
            unique=True,
            postgresql_where=text("external_payment_id IS NOT NULL"),
        ),
        {"schema": "public"},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("public.tenants.id", ondelete="CASCADE"),
        nullable=False,
    )
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    reason: Mapped[str] = mapped_column(String(64), nullable=False)
    reference_shop_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("public.global_shops.id", ondelete="SET NULL"),
    )
    external_payment_id: Mapped[str | None] = mapped_column(String(255))
    note: Mapped[str | None] = mapped_column(Text)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("public.users.id", ondelete="SET NULL"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )

    tenant: Mapped["Tenant"] = relationship(back_populates="ledger_entries")


class TenantLiveSearchLog(Base):
    """
    Protokolliert kostenauslösende Live-SERP-Cache-Miss-Suchen pro Mandant zur
    Durchsetzung des Free-Plan-Limits (max. 3 Live-Cache-Miss-Suchen pro 24h).
    """

    __tablename__ = "tenant_live_search_logs"
    __table_args__ = (
        Index("ix_tenant_live_search_logs_window", "tenant_id", "created_at"),
        {"schema": "public"},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("public.tenants.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("public.users.id", ondelete="SET NULL"),
    )
    query_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    query_text: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )


# ============================================================================
# EBENE 3: Mandanten-Overlay (Tenant-spezifische Shop-Profile & Listen, RLS)
# ============================================================================


class TenantShopProfile(Base):
    __tablename__ = "tenant_shop_profiles"
    __table_args__ = (
        UniqueConstraint("tenant_id", "shop_id", name="uq_tenant_shop_profiles_tenant_shop"),
        CheckConstraint(
            "icp_score IS NULL OR (icp_score >= 0 AND icp_score <= 100)",
            name="icp_score_bounds",
        ),
        CheckConstraint(
            "hubspot_sync_status IS NULL OR hubspot_sync_status IN ('pending', 'synced', 'failed')",
            name="valid_hubspot_sync_status",
        ),
        Index("ix_tenant_shop_profiles_tenant_unlocked", "tenant_id", "is_unlocked"),
        Index("ix_tenant_shop_profiles_tenant_score", "tenant_id", "icp_score"),
        {"schema": "public"},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("public.tenants.id", ondelete="CASCADE"),
        nullable=False,
    )
    shop_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("public.global_shops.id", ondelete="CASCADE"),
        nullable=False,
    )
    icp_score: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    icp_breakdown: Mapped[dict] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    is_unlocked: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    unlocked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    is_blacklisted: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    notes: Mapped[str | None] = mapped_column(Text)
    hubspot_company_id: Mapped[str | None] = mapped_column(Text)
    hubspot_sync_status: Mapped[str | None] = mapped_column(String(32))
    hubspot_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )

    shop: Mapped["GlobalShop"] = relationship()


class TenantList(Base):
    __tablename__ = "tenant_lists"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_tenant_lists_tenant_name"),
        Index("ix_tenant_lists_tenant_id", "tenant_id"),
        {"schema": "public"},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("public.tenants.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )

    items: Mapped[list["TenantListItem"]] = relationship(
        back_populates="tenant_list",
        cascade="all, delete-orphan",
    )


class TenantListItem(Base):
    __tablename__ = "tenant_list_items"
    __table_args__ = (
        Index("ix_tenant_list_items_profile_id", "profile_id"),
        {"schema": "public"},
    )

    list_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("public.tenant_lists.id", ondelete="CASCADE"),
        primary_key=True,
    )
    profile_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("public.tenant_shop_profiles.id", ondelete="CASCADE"),
        primary_key=True,
    )
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )

    tenant_list: Mapped["TenantList"] = relationship(back_populates="items")
    profile: Mapped["TenantShopProfile"] = relationship()


# ============================================================================
# EBENE 2/3 ERWEITERUNG (Phase 4): Agency API-Keys & Outbound-Webhooks (RLS)
# ============================================================================


class TenantApiKey(Base):
    __tablename__ = "tenant_api_keys"
    __table_args__ = (
        Index("ix_tenant_api_keys_tenant_active", "tenant_id", "revoked_at"),
        {"schema": "public"},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("public.tenants.id", ondelete="CASCADE"),
        nullable=False,
    )
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("public.users.id", ondelete="SET NULL"),
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    key_prefix: Mapped[str] = mapped_column(String(24), nullable=False)
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )


class TenantWebhookEndpoint(Base):
    __tablename__ = "tenant_webhook_endpoints"
    __table_args__ = (
        Index("ix_tenant_webhook_endpoints_tenant_active", "tenant_id", "is_active"),
        {"schema": "public"},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("public.tenants.id", ondelete="CASCADE"),
        nullable=False,
    )
    target_url: Mapped[str] = mapped_column(Text, nullable=False)
    signing_secret_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    events: Mapped[list] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
    )
    last_triggered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
