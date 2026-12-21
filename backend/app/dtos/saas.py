from datetime import datetime
from decimal import Decimal
from typing import Literal
import uuid

from pydantic import BaseModel, Field

from app.db.models.saas_models import (
    CreditLedgerReasonLiteral,
    PlanTierLiteral,
    TenantUserRoleLiteral,
)
from app.dtos.icp_profiles import IcpProfileConfig

CacheStatusLiteral = Literal[
    "hit",
    "stale_revalidating",
    "refreshed",
    "cold_miss_fetched",
    "cold_miss_queued",
    "cache_only",
]

# --- Auth & Tenant Info ---


class SaasRegisterRequest(BaseModel):
    email: str = Field(min_length=5, max_length=255)
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(min_length=2, max_length=160)
    tenant_name: str = Field(min_length=2, max_length=200)


class SaasLoginRequest(BaseModel):
    email: str = Field(min_length=5, max_length=255)
    password: str = Field(min_length=1, max_length=128)


class TenantMeRead(BaseModel):
    tenant_id: uuid.UUID
    tenant_name: str
    plan_tier: PlanTierLiteral
    credit_balance: int
    remaining_live_searches_24h: int
    daily_live_search_limit: int
    is_system_admin: bool
    user_id: uuid.UUID
    email: str
    full_name: str | None
    role: TenantUserRoleLiteral


# --- Contacts (mit PII-Masking) & Shops ---


class SaasContactRead(BaseModel):
    id: uuid.UUID
    full_name: str | None
    role: str | None
    email: str | None
    phone: str | None
    linkedin_url: str | None
    is_masked: bool
    verified_at: datetime | None = None


class SaasShopOverlayRead(BaseModel):
    profile_id: uuid.UUID | None = None
    icp_score: Decimal | None = None
    icp_breakdown: dict = Field(default_factory=dict)
    is_unlocked: bool = False
    unlocked_at: datetime | None = None
    is_blacklisted: bool = False
    notes: str | None = None
    hubspot_company_id: str | None = None
    hubspot_sync_status: str | None = None
    hubspot_synced_at: datetime | None = None


class SaasShopRead(BaseModel):
    id: uuid.UUID
    domain: str
    canonical_url: str | None = None
    company_name: str | None = None
    legal_form: str | None = None
    vat_id: str | None = None
    country_code: str | None = None
    postal_code: str | None = None
    city: str | None = None
    shop_system: str | None = None
    is_ecommerce_shop: bool
    tech_stack: dict = Field(default_factory=dict)
    fulfillment_signals: dict = Field(default_factory=dict)
    traffic_estimate: int | None = None
    dataforseo_fetched_at: datetime | None = None
    crawler_fetched_at: datetime | None = None
    contacts_available_count: int
    contacts_masked: bool
    contacts: list[SaasContactRead] = Field(default_factory=list)
    tenant_profile: SaasShopOverlayRead


class SaasShopListResponse(BaseModel):
    items: list[SaasShopRead]
    total: int
    limit: int
    offset: int


class SaasNicheDiscoveryRequest(BaseModel):
    query_text: str = Field(min_length=2, max_length=200)
    country_code: str = Field(default="DE", min_length=2, max_length=2)
    language_code: str = Field(default="de", min_length=2, max_length=10)
    depth: int = Field(default=10, ge=1, le=50)
    allow_live_discovery: bool = True


class SaasNicheDiscoveryResponse(BaseModel):
    query_text: str
    query_hash: str
    cache_status: CacheStatusLiteral
    quota_consumed: bool
    remaining_live_searches_24h: int
    enqueued_crawler_jobs: int
    items: list[SaasShopRead]


class SaasDomainLookupRequest(BaseModel):
    domain_or_url: str = Field(min_length=3, max_length=500)
    prefer_async_refresh: bool = True


class SaasDomainLookupResponse(BaseModel):
    cache_status: CacheStatusLiteral
    enqueued_refresh_job_id: uuid.UUID | None = None
    shop: SaasShopRead


class SaasShopUnlockResponse(BaseModel):
    shop_id: uuid.UUID
    profile_id: uuid.UUID
    already_unlocked: bool
    credits_charged: int
    remaining_credits: int
    traffic_enrichment_triggered: bool
    shop: SaasShopRead


class SaasShopOverlayUpdateRequest(BaseModel):
    notes: str | None = Field(default=None, max_length=4000)
    is_blacklisted: bool | None = None


# --- Credits & ICP ---


class CreditLedgerEntryRead(BaseModel):
    id: uuid.UUID
    amount: int
    reason: str
    reference_shop_id: uuid.UUID | None = None
    external_payment_id: str | None = None
    note: str | None = None
    created_at: datetime


class CreditLedgerOverviewResponse(BaseModel):
    credit_balance: int
    entries: list[CreditLedgerEntryRead]


class TenantIcpUpdateResponse(BaseModel):
    rescored_profiles: int
    icp_weights: IcpProfileConfig


# --- Lists ---


class TenantListCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=160)


class TenantListAddItemRequest(BaseModel):
    shop_id: uuid.UUID


class TenantListRead(BaseModel):
    id: uuid.UUID
    name: str
    items_count: int
    created_at: datetime


class TenantListDetailRead(BaseModel):
    id: uuid.UUID
    name: str
    created_at: datetime
    shops: list[SaasShopRead]


# --- Admin & DSGVO ---


class AdminGrantCreditsRequest(BaseModel):
    amount: int = Field(ge=-100000, le=100000)
    reason: CreditLedgerReasonLiteral = "manual_grant"
    external_payment_id: str | None = Field(default=None, max_length=255)
    note: str | None = Field(default=None, max_length=500)


class AdminUpdatePlanRequest(BaseModel):
    plan_tier: PlanTierLiteral
    daily_live_search_limit: int | None = Field(default=None, ge=0, le=100000)


class GdprOptOutRequest(BaseModel):
    email: str | None = Field(default=None, max_length=255)
    domain: str | None = Field(default=None, max_length=255)


class GdprOptOutResponse(BaseModel):
    opted_out_contacts: int
    message: str


# --- Phase 4: HubSpot CRM (Agency), Stripe Billing, Team-Seats, API-Keys & Webhooks ---


class HubSpotTokenConnectRequest(BaseModel):
    access_token: str = Field(min_length=8, max_length=512)


class HubSpotStatusRead(BaseModel):
    is_connected: bool
    masked_token: str | None = None


class HubSpotShopSyncResponse(BaseModel):
    shop_id: uuid.UUID
    domain: str
    hubspot_company_id: str | None = None
    sync_status: str
    action: str
    error: str | None = None


class StripeCheckoutCreateRequest(BaseModel):
    checkout_kind: Literal["subscription", "topup"]
    target_plan: Literal["pro", "agency"] | None = None
    credits_amount: int | None = Field(default=None, ge=1, le=100000)
    success_url: str = Field(
        default="http://127.0.0.1:8000/dashboard?billing=success",
        min_length=8,
        max_length=500,
    )
    cancel_url: str = Field(
        default="http://127.0.0.1:8000/dashboard?billing=cancel",
        min_length=8,
        max_length=500,
    )


class StripeCheckoutCreateResponse(BaseModel):
    session_id: str
    checkout_url: str


class StripePortalCreateRequest(BaseModel):
    return_url: str = Field(
        default="http://127.0.0.1:8000/dashboard",
        min_length=8,
        max_length=500,
    )


class StripePortalCreateResponse(BaseModel):
    portal_url: str


class StripeWebhookAckResponse(BaseModel):
    event_id: str
    event_type: str
    handled: bool
    credits_granted: int = 0
    updated_plan_tier: str | None = None


class TeamMemberCreateRequest(BaseModel):
    email: str = Field(min_length=5, max_length=255)
    full_name: str = Field(min_length=2, max_length=160)
    password: str = Field(min_length=8, max_length=128)
    role: TenantUserRoleLiteral = "member"


class TeamMemberRead(BaseModel):
    id: uuid.UUID
    email: str
    full_name: str | None = None
    role: TenantUserRoleLiteral
    is_active: bool
    created_at: datetime


class ApiKeyCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class ApiKeyRead(BaseModel):
    id: uuid.UUID
    name: str
    key_prefix: str
    last_used_at: datetime | None = None
    created_at: datetime


class ApiKeyCreatedResponse(BaseModel):
    api_key: ApiKeyRead
    plaintext_key: str


class WebhookEndpointCreateRequest(BaseModel):
    target_url: str = Field(min_length=8, max_length=500)
    events: list[str] = Field(min_length=1, max_length=10)


class WebhookEndpointRead(BaseModel):
    id: uuid.UUID
    target_url: str
    events: list[str]
    is_active: bool
    last_triggered_at: datetime | None = None
    last_error: str | None = None
    created_at: datetime


class WebhookEndpointCreatedResponse(BaseModel):
    webhook: WebhookEndpointRead
    signing_secret: str
