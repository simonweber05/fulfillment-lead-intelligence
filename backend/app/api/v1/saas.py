from collections.abc import Callable
from typing import Literal
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from redis.asyncio import Redis
from sqlalchemy.orm import Session

from app.api.deps import get_job_queue, get_redis_client, get_safe_http_client
from app.auth.auth_service import AuthConflictError, AuthError, AuthRateLimitError
from app.auth.security import SESSION_TTL_DAYS
from app.core.config import settings
from app.crawler.safe_client import SafeHttpClient
from app.crm.base import CrmConfigurationError
from app.db.session import get_db
from app.discovery.base import DiscoveryProviderError
from app.dtos.icp_profiles import IcpProfileConfig
from app.dtos.jobs import CancelJobsResponse
from app.dtos.saas import (
    AdminBatchCrawlResponse,
    AdminCampaignLaunchResponse,
    AdminCampaignPreviewResponse,
    AdminCampaignRequest,
    AdminGrantCreditsRequest,
    AdminSearchCacheRead,
    AdminShopQualificationUpdateRequest,
    AdminTenantRead,
    AdminUpdatePlanRequest,
    ApiKeyCreatedResponse,
    ApiKeyCreateRequest,
    ApiKeyRead,
    CreditLedgerEntryRead,
    CreditLedgerOverviewResponse,
    GdprOptOutRequest,
    GdprOptOutResponse,
    HubSpotShopSyncResponse,
    HubSpotStatusRead,
    HubSpotTokenConnectRequest,
    SaasBatchHubSpotSyncRequest,
    SaasBatchHubSpotSyncResponse,
    SaasChangeEmailRequest,
    SaasChangePasswordRequest,
    SaasDeleteAccountRequest,
    SaasDomainLookupRequest,
    SaasDomainLookupResponse,
    SaasForgotPasswordRequest,
    SaasForgotPasswordResponse,
    SaasLoginRequest,
    SaasNicheDiscoveryRequest,
    SaasNicheDiscoveryResponse,
    SaasOverviewResponse,
    SaasPasswordActionResponse,
    SaasProfileUpdateRequest,
    SaasRegisterRequest,
    SaasResetPasswordRequest,
    SaasRevokeSessionsResponse,
    SaasScoreAllResponse,
    SaasSessionRead,
    SaasShopListResponse,
    SaasShopOverlayUpdateRequest,
    SaasShopRead,
    SaasShopUnlockResponse,
    StripeCheckoutCreateRequest,
    StripeCheckoutCreateResponse,
    StripePortalCreateRequest,
    StripePortalCreateResponse,
    StripeWebhookAckResponse,
    TeamMemberCreateRequest,
    TeamMemberRead,
    TenantIcpUpdateResponse,
    TenantListAddItemRequest,
    TenantListCreateRequest,
    TenantListDetailRead,
    TenantListRead,
    TenantMeRead,
    WebhookEndpointCreatedResponse,
    WebhookEndpointCreateRequest,
    WebhookEndpointRead,
)
from app.saas.admin_service import SaasSystemAdminService
from app.saas.agency_service import AgencyManagementService
from app.saas.auth_service import (
    SAAS_SESSION_COOKIE_NAME,
    SaasAuthService,
    TenantAuthContext,
)
from app.saas.billing_service import (
    StripeBillingService,
    StripeConfigurationError,
    StripeSignatureError,
    StripeUpstreamError,
)
from app.saas.cache_service import (
    LiveDiscoveryQuotaExceededError,
    OnDemandCacheService,
)
from app.saas.credit_service import (
    CreditLedgerService,
    InsufficientCreditsError,
    ShopUnlockBlockedError,
)
from app.saas.gdpr_service import GdprOptOutService
from app.saas.hubspot_service import TenantHubSpotService
from app.saas.rate_limit import saas_rate_limiter
from app.saas.scoring_service import PlanFeatureForbiddenError, TenantScoringService
from app.saas.shop_service import TenantListConflictError, TenantShopService
from app.scripts.seed_saas_from_legacy import admin_update_tenant_plan
from app.workers.queue import RedisJobQueue

router = APIRouter(prefix="/saas", tags=["saas"])


def _client_ip(request: Request) -> str:
    return request.client.host if request.client and request.client.host else "unknown"


def _is_secure_cookie(request: Request) -> bool:
    if request.url.scheme == "https":
        return True
    return settings.app_env.strip().lower() in {"prod", "production", "staging"}


def _set_saas_cookie(response: Response, token: str, *, request: Request) -> None:
    response.set_cookie(
        key=SAAS_SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_DAYS * 24 * 3600,
        httponly=True,
        samesite="lax",
        secure=_is_secure_cookie(request),
        path="/",
    )


def _clear_saas_cookie(response: Response, *, request: Request) -> None:
    response.delete_cookie(
        key=SAAS_SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=_is_secure_cookie(request),
    )


def _extract_saas_token(request: Request) -> str | None:
    auth_header = (request.headers.get("authorization") or "").strip()
    if auth_header.lower().startswith("bearer "):
        bearer_val = auth_header[7:].strip()
        if bearer_val:
            return bearer_val
    return request.cookies.get(SAAS_SESSION_COOKIE_NAME)


async def _enforce_rate_limit(
    redis_client: Redis | None,
    bucket: str,
    key: str,
    *,
    max_requests: int,
    window_seconds: int,
) -> None:
    retry_after = await saas_rate_limiter.check(
        redis_client,
        bucket,
        key,
        max_requests=max_requests,
        window_seconds=window_seconds,
    )
    if retry_after is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Rate-Limit erreicht. Bitte in {retry_after} Sekunden erneut versuchen.",
            headers={"Retry-After": str(retry_after)},
        )


def get_saas_auth_service(db: Session = Depends(get_db)) -> SaasAuthService:
    return SaasAuthService(db)


def get_saas_cache_service(
    db: Session = Depends(get_db),
    http_client: SafeHttpClient = Depends(get_safe_http_client),
    redis_client: Redis = Depends(get_redis_client),
    queue: RedisJobQueue = Depends(get_job_queue),
) -> OnDemandCacheService:
    return OnDemandCacheService(
        db,
        http_client=http_client,
        redis_client=redis_client,
        job_queue=queue,
    )


def get_saas_credit_service(
    db: Session = Depends(get_db),
    queue: RedisJobQueue = Depends(get_job_queue),
) -> CreditLedgerService:
    return CreditLedgerService(db, job_queue=queue)


def get_saas_shop_service(db: Session = Depends(get_db)) -> TenantShopService:
    return TenantShopService(db)


def get_saas_scoring_service(db: Session = Depends(get_db)) -> TenantScoringService:
    return TenantScoringService(db)


def get_gdpr_opt_out_service(db: Session = Depends(get_db)) -> GdprOptOutService:
    return GdprOptOutService(db)


def get_saas_hubspot_service(db: Session = Depends(get_db)) -> TenantHubSpotService:
    return TenantHubSpotService(db)


def get_saas_billing_service(db: Session = Depends(get_db)) -> StripeBillingService:
    return StripeBillingService(db)


def get_saas_agency_service(db: Session = Depends(get_db)) -> AgencyManagementService:
    return AgencyManagementService(db)


def get_saas_admin_service(
    db: Session = Depends(get_db),
    http_client: SafeHttpClient = Depends(get_safe_http_client),
    queue: RedisJobQueue = Depends(get_job_queue),
) -> SaasSystemAdminService:
    return SaasSystemAdminService(db, http_client=http_client, job_queue=queue)


def get_current_tenant_context(
    request: Request,
    auth_service: SaasAuthService = Depends(get_saas_auth_service),
) -> TenantAuthContext:
    token = _extract_saas_token(request)
    ctx = auth_service.authenticate_token(token)
    if ctx is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Nicht angemeldet. Bitte im SaaS-Konto einloggen.",
        )
    return ctx


def require_plan(*allowed_plans: str) -> Callable[[TenantAuthContext], TenantAuthContext]:
    allowed_set = frozenset(allowed_plans)

    def _guard(
        ctx: TenantAuthContext = Depends(get_current_tenant_context),
    ) -> TenantAuthContext:
        if ctx.is_system_admin or ctx.plan_tier in allowed_set:
            return ctx
        plans_label = " / ".join(allowed_plans)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"Plan-Upgrade erforderlich: Aktueller Plan '{ctx.plan_tier}', "
                f"benötigt: {plans_label}."
            ),
        )

    return _guard


def require_system_admin(
    ctx: TenantAuthContext = Depends(get_current_tenant_context),
) -> TenantAuthContext:
    if not ctx.is_system_admin or ctx.role != "owner":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="System-Administratorrechte erforderlich.",
        )
    return ctx


def _build_me_read(
    ctx: TenantAuthContext,
    cache_svc: OnDemandCacheService,
) -> TenantMeRead:
    remaining, effective_limit, _ = cache_svc.get_remaining_live_searches_24h(
        ctx.tenant_id
    )
    return TenantMeRead(
        tenant_id=ctx.tenant_id,
        tenant_name=ctx.tenant_name,
        plan_tier=ctx.plan_tier,  # type: ignore[arg-type]
        credit_balance=ctx.credit_balance,
        remaining_live_searches_24h=remaining,
        daily_live_search_limit=effective_limit,
        is_system_admin=ctx.is_system_admin,
        user_id=ctx.user_id,
        email=ctx.email,
        full_name=ctx.full_name,
        role=ctx.role,  # type: ignore[arg-type]
        created_at=ctx.created_at,
        last_login_at=ctx.last_login_at,
        password_changed_at=ctx.password_changed_at,
    )


# ============================================================================
# 1. Auth & Mandanten-Kontext
# ============================================================================


@router.post(
    "/auth/register",
    response_model=TenantMeRead,
    status_code=status.HTTP_201_CREATED,
)
async def saas_register(
    payload: SaasRegisterRequest,
    request: Request,
    response: Response,
    redis_client: Redis = Depends(get_redis_client),
    auth_service: SaasAuthService = Depends(get_saas_auth_service),
    cache_service: OnDemandCacheService = Depends(get_saas_cache_service),
) -> TenantMeRead:
    await _enforce_rate_limit(
        redis_client,
        "saas_register",
        _client_ip(request),
        max_requests=10,
        window_seconds=60,
    )
    try:
        ctx, token = auth_service.register_tenant_and_owner(
            email=payload.email,
            password=payload.password,
            full_name=payload.full_name,
            tenant_name=payload.tenant_name,
            ip_address=_client_ip(request),
            user_agent=request.headers.get("user-agent"),
        )
    except AuthConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except AuthError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    _set_saas_cookie(response, token, request=request)
    return _build_me_read(ctx, cache_service)


@router.post("/auth/login", response_model=TenantMeRead)
async def saas_login(
    payload: SaasLoginRequest,
    request: Request,
    response: Response,
    redis_client: Redis = Depends(get_redis_client),
    auth_service: SaasAuthService = Depends(get_saas_auth_service),
    cache_service: OnDemandCacheService = Depends(get_saas_cache_service),
) -> TenantMeRead:
    await _enforce_rate_limit(
        redis_client,
        "saas_login",
        _client_ip(request),
        max_requests=15,
        window_seconds=60,
    )
    try:
        ctx, token = auth_service.login(
            email=payload.email,
            password=payload.password,
            ip_address=_client_ip(request),
            user_agent=request.headers.get("user-agent"),
        )
    except AuthRateLimitError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from exc
    except AuthError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
        ) from exc

    _set_saas_cookie(response, token, request=request)
    return _build_me_read(ctx, cache_service)


@router.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
def saas_logout(
    request: Request,
    response: Response,
    auth_service: SaasAuthService = Depends(get_saas_auth_service),
) -> Response:
    auth_service.logout(_extract_saas_token(request))
    _clear_saas_cookie(response, request=request)
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers=response.headers)


@router.get("/auth/me", response_model=TenantMeRead)
def saas_get_me(
    ctx: TenantAuthContext = Depends(get_current_tenant_context),
    cache_service: OnDemandCacheService = Depends(get_saas_cache_service),
) -> TenantMeRead:
    return _build_me_read(ctx, cache_service)


@router.patch("/auth/me", response_model=TenantMeRead)
def saas_update_me(
    payload: SaasProfileUpdateRequest,
    ctx: TenantAuthContext = Depends(get_current_tenant_context),
    auth_service: SaasAuthService = Depends(get_saas_auth_service),
    cache_service: OnDemandCacheService = Depends(get_saas_cache_service),
) -> TenantMeRead:
    try:
        updated = auth_service.update_profile(
            ctx=ctx,
            full_name=payload.full_name,
            tenant_name=payload.tenant_name,
        )
    except AuthError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    return _build_me_read(updated, cache_service)


@router.post("/auth/change-email", response_model=TenantMeRead)
async def saas_change_email(
    payload: SaasChangeEmailRequest,
    redis_client: Redis = Depends(get_redis_client),
    ctx: TenantAuthContext = Depends(get_current_tenant_context),
    auth_service: SaasAuthService = Depends(get_saas_auth_service),
    cache_service: OnDemandCacheService = Depends(get_saas_cache_service),
) -> TenantMeRead:
    await _enforce_rate_limit(
        redis_client,
        "saas_change_email",
        str(ctx.user_id),
        max_requests=10,
        window_seconds=60,
    )
    try:
        updated = auth_service.change_email(
            ctx=ctx,
            new_email=payload.new_email,
            current_password=payload.current_password,
        )
    except AuthConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except AuthError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return _build_me_read(updated, cache_service)


@router.post("/auth/change-password", response_model=SaasPasswordActionResponse)
async def saas_change_password(
    payload: SaasChangePasswordRequest,
    request: Request,
    response: Response,
    redis_client: Redis = Depends(get_redis_client),
    ctx: TenantAuthContext = Depends(get_current_tenant_context),
    auth_service: SaasAuthService = Depends(get_saas_auth_service),
) -> SaasPasswordActionResponse:
    await _enforce_rate_limit(
        redis_client,
        "saas_change_password",
        str(ctx.user_id),
        max_requests=10,
        window_seconds=60,
    )
    try:
        rotated_token = auth_service.change_password(
            ctx=ctx,
            current_password=payload.current_password,
            new_password=payload.new_password,
            ip_address=_client_ip(request),
            user_agent=request.headers.get("user-agent"),
        )
    except AuthError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    _set_saas_cookie(response, rotated_token, request=request)
    return SaasPasswordActionResponse(
        message="Dein Passwort wurde erfolgreich geändert und andere Sitzungen wurden abgemeldet."
    )


@router.post("/auth/forgot-password", response_model=SaasForgotPasswordResponse)
async def saas_forgot_password(
    payload: SaasForgotPasswordRequest,
    request: Request,
    redis_client: Redis = Depends(get_redis_client),
    auth_service: SaasAuthService = Depends(get_saas_auth_service),
) -> SaasForgotPasswordResponse:
    await _enforce_rate_limit(
        redis_client,
        "saas_forgot_password",
        _client_ip(request),
        max_requests=6,
        window_seconds=60,
    )
    base_url = str(request.base_url).rstrip("/")
    return auth_service.request_password_reset(email=payload.email, base_url=base_url)


@router.post("/auth/reset-password", response_model=SaasPasswordActionResponse)
async def saas_reset_password(
    payload: SaasResetPasswordRequest,
    request: Request,
    redis_client: Redis = Depends(get_redis_client),
    auth_service: SaasAuthService = Depends(get_saas_auth_service),
) -> SaasPasswordActionResponse:
    await _enforce_rate_limit(
        redis_client,
        "saas_reset_password",
        _client_ip(request),
        max_requests=10,
        window_seconds=60,
    )
    try:
        auth_service.reset_password(
            raw_token=payload.token,
            new_password=payload.new_password,
        )
    except AuthError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return SaasPasswordActionResponse(
        message="Dein Passwort wurde erfolgreich zurückgesetzt. Du kannst dich jetzt anmelden."
    )


@router.get("/auth/sessions", response_model=list[SaasSessionRead])
def saas_list_sessions(
    ctx: TenantAuthContext = Depends(get_current_tenant_context),
    auth_service: SaasAuthService = Depends(get_saas_auth_service),
) -> list[SaasSessionRead]:
    return auth_service.list_sessions(ctx=ctx)


@router.delete("/auth/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
def saas_revoke_session(
    session_id: uuid.UUID,
    request: Request,
    response: Response,
    ctx: TenantAuthContext = Depends(get_current_tenant_context),
    auth_service: SaasAuthService = Depends(get_saas_auth_service),
) -> Response:
    try:
        was_current = auth_service.revoke_session(ctx=ctx, session_id=session_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if was_current:
        _clear_saas_cookie(response, request=request)
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers=response.headers)


@router.post("/auth/sessions/revoke-others", response_model=SaasRevokeSessionsResponse)
def saas_revoke_other_sessions(
    ctx: TenantAuthContext = Depends(get_current_tenant_context),
    auth_service: SaasAuthService = Depends(get_saas_auth_service),
) -> SaasRevokeSessionsResponse:
    revoked = auth_service.revoke_other_sessions(ctx=ctx)
    return SaasRevokeSessionsResponse(
        revoked_count=revoked,
        message=(
            f"{revoked} andere aktive Sitzung(en) abgemeldet."
            if revoked > 0
            else "Keine weiteren aktiven Sitzungen vorhanden."
        ),
    )


@router.post("/auth/delete-account", status_code=status.HTTP_204_NO_CONTENT)
async def saas_delete_account(
    payload: SaasDeleteAccountRequest,
    request: Request,
    response: Response,
    redis_client: Redis = Depends(get_redis_client),
    ctx: TenantAuthContext = Depends(get_current_tenant_context),
    auth_service: SaasAuthService = Depends(get_saas_auth_service),
) -> Response:
    await _enforce_rate_limit(
        redis_client,
        "saas_delete_account",
        str(ctx.user_id),
        max_requests=5,
        window_seconds=60,
    )
    try:
        auth_service.delete_account(ctx=ctx, current_password=payload.current_password)
    except AuthError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    _clear_saas_cookie(response, request=request)
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers=response.headers)


@router.get("/overview", response_model=SaasOverviewResponse)
def get_saas_overview(
    ctx: TenantAuthContext = Depends(get_current_tenant_context),
    shop_service: TenantShopService = Depends(get_saas_shop_service),
) -> SaasOverviewResponse:
    return shop_service.get_tenant_overview(
        tenant_id=ctx.tenant_id,
        plan_tier=ctx.plan_tier,
        is_system_admin=ctx.is_system_admin,
    )


# ============================================================================
# 2. Shops: Suche, 30-Tage-Cache, Unlock (Credits) & CSV-Export
# ============================================================================


@router.get("/shops", response_model=SaasShopListResponse)
def list_saas_shops(
    search: str | None = Query(default=None, max_length=120),
    country_code: str | None = Query(default=None, min_length=2, max_length=2),
    shop_system: str | None = Query(default=None, min_length=1, max_length=64),
    ecommerce_only: bool = Query(default=False),
    min_traffic: int | None = Query(default=None, ge=0),
    unlocked_only: bool = Query(default=False),
    exclude_blacklisted: bool = Query(default=True),
    list_id: uuid.UUID | None = Query(default=None),
    tier: str | None = Query(default=None, max_length=32),
    lead_type: str | None = Query(default=None, max_length=32),
    sku_filter: str | None = Query(default=None, max_length=32),
    min_monthly_revenue_eur: float | None = Query(default=None, ge=0),
    monthly_order_range: str | None = Query(default=None, max_length=32),
    qualified_only: bool = Query(default=False),
    sort_by: str = Query(default="score_desc", max_length=32),
    limit: int = Query(default=50, ge=0, le=2000),
    offset: int = Query(default=0, ge=0),
    ctx: TenantAuthContext = Depends(get_current_tenant_context),
    shop_service: TenantShopService = Depends(get_saas_shop_service),
) -> SaasShopListResponse:
    return shop_service.list_shops_for_tenant(
        tenant_id=ctx.tenant_id,
        plan_tier=ctx.plan_tier,
        is_system_admin=ctx.is_system_admin,
        search=search,
        country_code=country_code,
        shop_system=shop_system,
        ecommerce_only=ecommerce_only,
        min_traffic=min_traffic,
        unlocked_only=unlocked_only,
        exclude_blacklisted=exclude_blacklisted,
        list_id=list_id,
        tier=tier,
        lead_type=lead_type,
        sku_filter=sku_filter,
        min_monthly_revenue_eur=min_monthly_revenue_eur,
        monthly_order_range=monthly_order_range,
        qualified_only=qualified_only,
        sort_by=sort_by,
        limit=limit,
        offset=offset,
    )


@router.get("/shops/export/csv")
def export_unlocked_shops_csv(
    delimiter: Literal[",", ";"] = Query(default=","),
    unlocked_only: bool = Query(default=True),
    search: str | None = Query(default=None, max_length=120),
    shop_system: str | None = Query(default=None, max_length=64),
    tier: str | None = Query(default=None, max_length=32),
    qualified_only: bool = Query(default=False),
    limit: int = Query(default=2000, ge=1, le=10000),
    ctx: TenantAuthContext = Depends(require_plan("pro", "agency")),
    shop_service: TenantShopService = Depends(get_saas_shop_service),
) -> Response:
    csv_body = shop_service.export_unlocked_shops_csv(
        tenant_id=ctx.tenant_id,
        plan_tier=ctx.plan_tier,
        is_system_admin=ctx.is_system_admin,
        unlocked_only=unlocked_only,
        search=search,
        shop_system=shop_system,
        tier=tier,
        qualified_only=qualified_only,
        delimiter=delimiter,
        limit=limit,
    )
    return Response(
        content=csv_body,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="unlocked_leads.csv"'},
    )


@router.post("/shops/score-all", response_model=SaasScoreAllResponse)
def score_all_tenant_shops(
    limit: int = Query(default=1000, ge=1, le=5000),
    ctx: TenantAuthContext = Depends(get_current_tenant_context),
    scoring_service: TenantScoringService = Depends(get_saas_scoring_service),
) -> SaasScoreAllResponse:
    count = scoring_service.score_all_shops_for_tenant(
        tenant_id=ctx.tenant_id,
        limit=limit,
    )
    return SaasScoreAllResponse(rescored_count=count)


@router.post("/shops/discover", response_model=SaasNicheDiscoveryResponse)
async def discover_niche_shops(
    payload: SaasNicheDiscoveryRequest,
    ctx: TenantAuthContext = Depends(get_current_tenant_context),
    cache_service: OnDemandCacheService = Depends(get_saas_cache_service),
    shop_service: TenantShopService = Depends(get_saas_shop_service),
) -> SaasNicheDiscoveryResponse:
    try:
        res = await cache_service.discover_niche_shops(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            query_text=payload.query_text,
            country_code=payload.country_code,
            language_code=payload.language_code,
            depth=payload.depth,
            allow_live_discovery=payload.allow_live_discovery,
        )
    except LiveDiscoveryQuotaExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from exc
    except DiscoveryProviderError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    hydrated = shop_service.hydrate_shops_for_tenant(
        tenant_id=ctx.tenant_id,
        plan_tier=ctx.plan_tier,
        shops=res.shops,
        is_system_admin=ctx.is_system_admin,
    )
    return SaasNicheDiscoveryResponse(
        query_text=res.query_text,
        query_hash=res.query_hash,
        cache_status=res.cache_status,
        quota_consumed=res.quota_consumed,
        remaining_live_searches_24h=res.remaining_live_searches_24h,
        enqueued_crawler_jobs=res.enqueued_crawler_jobs,
        items=hydrated,
    )


@router.post("/shops/lookup-domain", response_model=SaasDomainLookupResponse)
async def lookup_shop_domain(
    payload: SaasDomainLookupRequest,
    redis_client: Redis = Depends(get_redis_client),
    ctx: TenantAuthContext = Depends(get_current_tenant_context),
    cache_service: OnDemandCacheService = Depends(get_saas_cache_service),
    shop_service: TenantShopService = Depends(get_saas_shop_service),
) -> SaasDomainLookupResponse:
    await _enforce_rate_limit(
        redis_client,
        "saas_domain_lookup",
        str(ctx.tenant_id),
        max_requests=30,
        window_seconds=60,
    )
    try:
        res = await cache_service.lookup_or_fetch_domain(
            payload.domain_or_url,
            prefer_async_refresh=payload.prefer_async_refresh,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    hydrated = shop_service.get_shop_for_tenant(
        tenant_id=ctx.tenant_id,
        plan_tier=ctx.plan_tier,
        shop_id=res.shop.id,
        is_system_admin=ctx.is_system_admin,
    )
    return SaasDomainLookupResponse(
        cache_status=res.cache_status,
        enqueued_refresh_job_id=res.enqueued_refresh_job_id,
        shop=hydrated,
    )


@router.get("/shops/{shop_id}", response_model=SaasShopRead)
def get_saas_shop_detail(
    shop_id: uuid.UUID,
    ctx: TenantAuthContext = Depends(get_current_tenant_context),
    shop_service: TenantShopService = Depends(get_saas_shop_service),
) -> SaasShopRead:
    try:
        return shop_service.get_shop_for_tenant(
            tenant_id=ctx.tenant_id,
            plan_tier=ctx.plan_tier,
            shop_id=shop_id,
            is_system_admin=ctx.is_system_admin,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/shops/{shop_id}/unlock", response_model=SaasShopUnlockResponse)
async def unlock_saas_shop(
    shop_id: uuid.UUID,
    ctx: TenantAuthContext = Depends(require_plan("pro", "agency")),
    credit_service: CreditLedgerService = Depends(get_saas_credit_service),
    shop_service: TenantShopService = Depends(get_saas_shop_service),
    agency_service: AgencyManagementService = Depends(get_saas_agency_service),
    queue: RedisJobQueue = Depends(get_job_queue),
) -> SaasShopUnlockResponse:
    try:
        unlock_res = await credit_service.unlock_shop(
            tenant_id=ctx.tenant_id,
            shop_id=shop_id,
            user_id=ctx.user_id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except InsufficientCreditsError as exc:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail=str(exc),
        ) from exc
    except ShopUnlockBlockedError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except PlanFeatureForbiddenError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc

    unmasked_shop = shop_service.get_shop_for_tenant(
        tenant_id=ctx.tenant_id,
        plan_tier=ctx.plan_tier,
        shop_id=shop_id,
        is_system_admin=ctx.is_system_admin,
    )
    if not unlock_res.already_unlocked and (ctx.plan_tier == "agency" or ctx.is_system_admin):
        await agency_service.enqueue_event_for_tenant(
            tenant_id=ctx.tenant_id,
            event_type="lead.unlocked",
            event_data={
                "shop_id": str(shop_id),
                "domain": unmasked_shop.domain,
                "company_name": unmasked_shop.company_name,
            },
            queue=queue,
        )
    return SaasShopUnlockResponse(
        shop_id=unlock_res.shop_id,
        profile_id=unlock_res.profile_id,
        already_unlocked=unlock_res.already_unlocked,
        credits_charged=unlock_res.credits_charged,
        remaining_credits=unlock_res.remaining_credits,
        traffic_enrichment_triggered=unlock_res.traffic_enrichment_triggered,
        shop=unmasked_shop,
    )


@router.patch("/shops/{shop_id}/profile", response_model=SaasShopRead)
def update_saas_shop_overlay(
    shop_id: uuid.UUID,
    payload: SaasShopOverlayUpdateRequest,
    ctx: TenantAuthContext = Depends(require_plan("pro", "agency")),
    shop_service: TenantShopService = Depends(get_saas_shop_service),
) -> SaasShopRead:
    try:
        return shop_service.update_shop_overlay(
            tenant_id=ctx.tenant_id,
            plan_tier=ctx.plan_tier,
            shop_id=shop_id,
            payload=payload,
            is_system_admin=ctx.is_system_admin,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


# ============================================================================
# 3. Individuelles ICP-Scoring & Credit-Ledger
# ============================================================================


@router.get("/icp-weights", response_model=IcpProfileConfig)
def get_tenant_icp_weights_endpoint(
    ctx: TenantAuthContext = Depends(get_current_tenant_context),
    scoring_service: TenantScoringService = Depends(get_saas_scoring_service),
) -> IcpProfileConfig:
    return scoring_service.get_tenant_icp_weights(tenant_id=ctx.tenant_id)


@router.put("/icp-weights", response_model=TenantIcpUpdateResponse)
def update_tenant_icp_weights(
    payload: IcpProfileConfig,
    ctx: TenantAuthContext = Depends(require_plan("pro", "agency")),
    scoring_service: TenantScoringService = Depends(get_saas_scoring_service),
) -> TenantIcpUpdateResponse:
    cfg, rescored = scoring_service.update_tenant_icp_weights(
        tenant_id=ctx.tenant_id,
        config=payload,
        rescore_existing_profiles=True,
    )
    return TenantIcpUpdateResponse(rescored_profiles=rescored, icp_weights=cfg)


@router.get("/credits/ledger", response_model=CreditLedgerOverviewResponse)
def get_tenant_credit_ledger(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: TenantAuthContext = Depends(get_current_tenant_context),
    credit_service: CreditLedgerService = Depends(get_saas_credit_service),
) -> CreditLedgerOverviewResponse:
    balance = credit_service.get_balance(ctx.tenant_id)
    rows = credit_service.list_ledger_entries(ctx.tenant_id, limit=limit, offset=offset)
    return CreditLedgerOverviewResponse(
        credit_balance=balance,
        entries=[
            CreditLedgerEntryRead(
                id=r.id,
                amount=r.amount,
                reason=r.reason,
                reference_shop_id=r.reference_shop_id,
                external_payment_id=r.external_payment_id,
                note=r.note,
                created_at=r.created_at,
            )
            for r in rows
        ],
    )


# ============================================================================
# 4. Mandanten-Listen (tenant_lists & tenant_list_items)
# ============================================================================


@router.get("/lists", response_model=list[TenantListRead])
def list_tenant_lists(
    ctx: TenantAuthContext = Depends(get_current_tenant_context),
    shop_service: TenantShopService = Depends(get_saas_shop_service),
) -> list[TenantListRead]:
    return shop_service.list_lists(tenant_id=ctx.tenant_id)


@router.post(
    "/lists",
    response_model=TenantListRead,
    status_code=status.HTTP_201_CREATED,
)
def create_tenant_list(
    payload: TenantListCreateRequest,
    ctx: TenantAuthContext = Depends(get_current_tenant_context),
    shop_service: TenantShopService = Depends(get_saas_shop_service),
) -> TenantListRead:
    try:
        return shop_service.create_list(tenant_id=ctx.tenant_id, name=payload.name)
    except TenantListConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


@router.get("/lists/{list_id}", response_model=TenantListDetailRead)
def get_tenant_list_detail(
    list_id: uuid.UUID,
    ctx: TenantAuthContext = Depends(get_current_tenant_context),
    shop_service: TenantShopService = Depends(get_saas_shop_service),
) -> TenantListDetailRead:
    try:
        return shop_service.get_list_detail(
            tenant_id=ctx.tenant_id,
            plan_tier=ctx.plan_tier,
            list_id=list_id,
            is_system_admin=ctx.is_system_admin,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/lists/{list_id}/items", response_model=TenantListDetailRead)
def add_shop_to_tenant_list(
    list_id: uuid.UUID,
    payload: TenantListAddItemRequest,
    ctx: TenantAuthContext = Depends(get_current_tenant_context),
    shop_service: TenantShopService = Depends(get_saas_shop_service),
) -> TenantListDetailRead:
    try:
        return shop_service.add_shop_to_list(
            tenant_id=ctx.tenant_id,
            plan_tier=ctx.plan_tier,
            list_id=list_id,
            shop_id=payload.shop_id,
            is_system_admin=ctx.is_system_admin,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.delete(
    "/lists/{list_id}/items/{shop_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def remove_shop_from_tenant_list(
    list_id: uuid.UUID,
    shop_id: uuid.UUID,
    ctx: TenantAuthContext = Depends(get_current_tenant_context),
    shop_service: TenantShopService = Depends(get_saas_shop_service),
) -> Response:
    try:
        shop_service.remove_shop_from_list(
            tenant_id=ctx.tenant_id,
            list_id=list_id,
            shop_id=shop_id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/lists/{list_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_tenant_list(
    list_id: uuid.UUID,
    ctx: TenantAuthContext = Depends(get_current_tenant_context),
    shop_service: TenantShopService = Depends(get_saas_shop_service),
) -> Response:
    try:
        shop_service.delete_list(tenant_id=ctx.tenant_id, list_id=list_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ============================================================================
# 5. DSGVO Globaler Opt-Out & System-Admin (Plan-/Credit-Vergabe)
# ============================================================================


@router.post("/gdpr/opt-out", response_model=GdprOptOutResponse)
async def submit_gdpr_opt_out(
    payload: GdprOptOutRequest,
    request: Request,
    redis_client: Redis = Depends(get_redis_client),
    gdpr_service: GdprOptOutService = Depends(get_gdpr_opt_out_service),
) -> GdprOptOutResponse:
    await _enforce_rate_limit(
        redis_client,
        "saas_gdpr_opt_out",
        _client_ip(request),
        max_requests=10,
        window_seconds=60,
    )
    try:
        affected = gdpr_service.record_opt_out(
            email=payload.email,
            domain=payload.domain,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    return GdprOptOutResponse(
        opted_out_contacts=affected,
        message=(
            "Ihr DSGVO-Widerspruch wurde verarbeitet; betroffene Kontaktdaten sind "
            "ab sofort mandantenübergreifend gesperrt."
        ),
    )


@router.post("/admin/tenants/{tenant_id}/credits")
def admin_grant_credits_endpoint(
    tenant_id: uuid.UUID,
    payload: AdminGrantCreditsRequest,
    ctx: TenantAuthContext = Depends(require_system_admin),
    credit_service: CreditLedgerService = Depends(get_saas_credit_service),
) -> dict[str, object]:
    try:
        res = credit_service.grant_credits(
            tenant_id=tenant_id,
            amount=payload.amount,
            reason=payload.reason,
            external_payment_id=payload.external_payment_id,
            note=payload.note,
            created_by_user_id=ctx.user_id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except (ValueError, InsufficientCreditsError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    return {
        "entry_id": str(res.entry_id),
        "tenant_id": str(res.tenant_id),
        "amount": res.amount,
        "new_balance": res.new_balance,
        "already_processed": res.already_processed,
    }


@router.patch("/admin/tenants/{tenant_id}/plan")
def admin_update_plan_endpoint(
    tenant_id: uuid.UUID,
    payload: AdminUpdatePlanRequest,
    _ctx: TenantAuthContext = Depends(require_system_admin),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    try:
        tenant = admin_update_tenant_plan(
            db,
            tenant_id=tenant_id,
            plan_tier=payload.plan_tier,
            daily_live_search_limit=payload.daily_live_search_limit,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    return {
        "tenant_id": str(tenant.id),
        "plan_tier": tenant.plan_tier,
        "daily_live_search_limit": tenant.daily_live_search_limit,
    }


@router.get("/admin/tenants", response_model=list[AdminTenantRead])
def admin_list_tenants_endpoint(
    ctx: TenantAuthContext = Depends(require_system_admin),
    admin_service: SaasSystemAdminService = Depends(get_saas_admin_service),
) -> list[AdminTenantRead]:
    return admin_service.list_tenants(acting_admin_tenant_id=ctx.tenant_id)


@router.post("/admin/campaigns/preview", response_model=AdminCampaignPreviewResponse)
def admin_preview_campaign_endpoint(
    payload: AdminCampaignRequest,
    _ctx: TenantAuthContext = Depends(require_system_admin),
    admin_service: SaasSystemAdminService = Depends(get_saas_admin_service),
) -> AdminCampaignPreviewResponse:
    try:
        return admin_service.preview_campaign(payload)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


@router.post("/admin/campaigns/launch", response_model=AdminCampaignLaunchResponse)
async def admin_launch_campaign_endpoint(
    payload: AdminCampaignRequest,
    ctx: TenantAuthContext = Depends(require_system_admin),
    admin_service: SaasSystemAdminService = Depends(get_saas_admin_service),
) -> AdminCampaignLaunchResponse:
    try:
        return await admin_service.launch_campaign(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            payload=payload,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


@router.get("/admin/search-cache", response_model=list[AdminSearchCacheRead])
def admin_list_search_cache_endpoint(
    limit: int = Query(default=100, ge=1, le=500),
    _ctx: TenantAuthContext = Depends(require_system_admin),
    admin_service: SaasSystemAdminService = Depends(get_saas_admin_service),
) -> list[AdminSearchCacheRead]:
    return admin_service.list_search_cache_history(limit=limit)


@router.post("/admin/pipeline/enqueue-unanalyzed", response_model=AdminBatchCrawlResponse)
async def admin_enqueue_unanalyzed_shops_endpoint(
    limit: int = Query(default=50, ge=1, le=500),
    max_subpages: int = Query(default=3, ge=1, le=10),
    include_stale: bool = Query(default=True),
    _ctx: TenantAuthContext = Depends(require_system_admin),
    admin_service: SaasSystemAdminService = Depends(get_saas_admin_service),
) -> AdminBatchCrawlResponse:
    return await admin_service.enqueue_unanalyzed_shops(
        limit=limit,
        max_subpages=max_subpages,
        include_stale=include_stale,
    )


@router.post("/admin/shops/{shop_id}/recrawl", response_model=SaasShopRead)
async def admin_recrawl_shop_endpoint(
    shop_id: uuid.UUID,
    ctx: TenantAuthContext = Depends(require_system_admin),
    admin_service: SaasSystemAdminService = Depends(get_saas_admin_service),
    shop_service: TenantShopService = Depends(get_saas_shop_service),
) -> SaasShopRead:
    try:
        await admin_service.recrawl_single_shop(
            tenant_id=ctx.tenant_id,
            shop_id=shop_id,
        )
        return shop_service.get_shop_for_tenant(
            tenant_id=ctx.tenant_id,
            plan_tier=ctx.plan_tier,
            shop_id=shop_id,
            is_system_admin=True,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.patch("/admin/shops/{shop_id}/qualification", response_model=SaasShopRead)
def admin_update_shop_qualification_endpoint(
    shop_id: uuid.UUID,
    payload: AdminShopQualificationUpdateRequest,
    ctx: TenantAuthContext = Depends(require_system_admin),
    admin_service: SaasSystemAdminService = Depends(get_saas_admin_service),
    shop_service: TenantShopService = Depends(get_saas_shop_service),
) -> SaasShopRead:
    try:
        admin_service.update_shop_qualification(
            tenant_id=ctx.tenant_id,
            shop_id=shop_id,
            payload=payload,
        )
        return shop_service.get_shop_for_tenant(
            tenant_id=ctx.tenant_id,
            plan_tier=ctx.plan_tier,
            shop_id=shop_id,
            is_system_admin=True,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/admin/jobs/metrics")
async def admin_get_queue_metrics_endpoint(
    _ctx: TenantAuthContext = Depends(require_system_admin),
    queue: RedisJobQueue = Depends(get_job_queue),
) -> dict[str, int]:
    return await queue.queue_metrics()


@router.post("/admin/jobs/cancel-all", response_model=CancelJobsResponse)
async def admin_cancel_all_jobs_endpoint(
    clear_processing: bool = Query(default=True),
    _ctx: TenantAuthContext = Depends(require_system_admin),
    queue: RedisJobQueue = Depends(get_job_queue),
) -> CancelJobsResponse:
    res = await queue.cancel_all_queued(
        clear_processing=clear_processing,
        reason="Pipeline manuell durch System-Admin gestoppt",
    )
    return CancelJobsResponse(**res, provider_filter=None)


@router.post("/admin/jobs/cancel-discovery", response_model=CancelJobsResponse)
async def admin_cancel_discovery_jobs_endpoint(
    _ctx: TenantAuthContext = Depends(require_system_admin),
    queue: RedisJobQueue = Depends(get_job_queue),
) -> CancelJobsResponse:
    res = await queue.cancel_queued_jobs(
        job_types={"saas.discover_niche", "discovery.run_query"},
        reason="Wartende Discovery-Jobs durch System-Admin abgebrochen",
    )
    return CancelJobsResponse(**res, provider_filter="dataforseo")


# ============================================================================
# 6. Phase 4: HubSpot CRM (Agency), Stripe Billing, Team-Seats, API-Keys & Webhooks
# ============================================================================


@router.get("/integrations/hubspot", response_model=HubSpotStatusRead)
def get_hubspot_status(
    ctx: TenantAuthContext = Depends(require_plan("agency")),
    hubspot_service: TenantHubSpotService = Depends(get_saas_hubspot_service),
) -> HubSpotStatusRead:
    st = hubspot_service.get_status(ctx.tenant_id)
    return HubSpotStatusRead(is_connected=st.is_connected, masked_token=st.masked_token)


@router.put("/integrations/hubspot", response_model=HubSpotStatusRead)
def connect_hubspot_integration(
    payload: HubSpotTokenConnectRequest,
    ctx: TenantAuthContext = Depends(require_plan("agency")),
    hubspot_service: TenantHubSpotService = Depends(get_saas_hubspot_service),
) -> HubSpotStatusRead:
    try:
        st = hubspot_service.connect_token(
            tenant_id=ctx.tenant_id,
            user_role=ctx.role,
            access_token=payload.access_token,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    return HubSpotStatusRead(is_connected=st.is_connected, masked_token=st.masked_token)


@router.delete("/integrations/hubspot", status_code=status.HTTP_204_NO_CONTENT)
def disconnect_hubspot_integration(
    ctx: TenantAuthContext = Depends(require_plan("agency")),
    hubspot_service: TenantHubSpotService = Depends(get_saas_hubspot_service),
) -> Response:
    try:
        hubspot_service.disconnect_token(tenant_id=ctx.tenant_id, user_role=ctx.role)
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/shops/{shop_id}/sync-hubspot", response_model=HubSpotShopSyncResponse)
async def sync_unlocked_shop_to_hubspot(
    shop_id: uuid.UUID,
    ctx: TenantAuthContext = Depends(require_plan("agency")),
    hubspot_service: TenantHubSpotService = Depends(get_saas_hubspot_service),
    agency_service: AgencyManagementService = Depends(get_saas_agency_service),
    queue: RedisJobQueue = Depends(get_job_queue),
) -> HubSpotShopSyncResponse:
    try:
        res = await hubspot_service.sync_unlocked_shop(
            tenant_id=ctx.tenant_id,
            shop_id=shop_id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ShopUnlockBlockedError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except CrmConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    if res.sync_status == "synced":
        await agency_service.enqueue_event_for_tenant(
            tenant_id=ctx.tenant_id,
            event_type="lead.hubspot_synced",
            event_data={
                "shop_id": str(res.shop_id),
                "domain": res.domain,
                "hubspot_company_id": res.hubspot_company_id,
                "action": res.action,
            },
            queue=queue,
        )

    return HubSpotShopSyncResponse(
        shop_id=res.shop_id,
        domain=res.domain,
        hubspot_company_id=res.hubspot_company_id,
        sync_status=res.sync_status,
        action=res.action,
        error=res.error,
    )


@router.post("/shops/sync-hubspot-batch", response_model=SaasBatchHubSpotSyncResponse)
async def sync_batch_shops_to_hubspot(
    payload: SaasBatchHubSpotSyncRequest,
    ctx: TenantAuthContext = Depends(require_plan("agency")),
    hubspot_service: TenantHubSpotService = Depends(get_saas_hubspot_service),
) -> SaasBatchHubSpotSyncResponse:
    try:
        res = await hubspot_service.sync_batch(
            tenant_id=ctx.tenant_id,
            shop_ids=payload.shop_ids,
            limit=payload.limit,
            qualified_only=payload.qualified_only,
        )
    except CrmConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    return SaasBatchHubSpotSyncResponse(
        created=res["created"],
        updated=res["updated"],
        failed=res["failed"],
        skipped=res["skipped"],
    )


@router.post("/billing/checkout-session", response_model=StripeCheckoutCreateResponse)
async def create_stripe_checkout_session(
    payload: StripeCheckoutCreateRequest,
    ctx: TenantAuthContext = Depends(get_current_tenant_context),
    billing_service: StripeBillingService = Depends(get_saas_billing_service),
) -> StripeCheckoutCreateResponse:
    try:
        res = await billing_service.create_checkout_session(
            tenant_id=ctx.tenant_id,
            user_role=ctx.role,
            user_email=ctx.email,
            checkout_kind=payload.checkout_kind,
            target_plan=payload.target_plan,
            credits_amount=payload.credits_amount,
            success_url=payload.success_url,
            cancel_url=payload.cancel_url,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except (StripeConfigurationError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    except StripeUpstreamError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    return StripeCheckoutCreateResponse(
        session_id=res.session_id,
        checkout_url=res.checkout_url,
    )


@router.post("/billing/portal-session", response_model=StripePortalCreateResponse)
async def create_stripe_portal_session(
    payload: StripePortalCreateRequest,
    ctx: TenantAuthContext = Depends(get_current_tenant_context),
    billing_service: StripeBillingService = Depends(get_saas_billing_service),
) -> StripePortalCreateResponse:
    try:
        res = await billing_service.create_billing_portal_session(
            tenant_id=ctx.tenant_id,
            user_role=ctx.role,
            return_url=payload.return_url,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except (StripeConfigurationError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    except StripeUpstreamError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    return StripePortalCreateResponse(portal_url=res.portal_url)


@router.post("/billing/webhooks/stripe", response_model=StripeWebhookAckResponse)
async def receive_stripe_webhook(
    request: Request,
    billing_service: StripeBillingService = Depends(get_saas_billing_service),
) -> StripeWebhookAckResponse:
    raw_body = await request.body()
    sig_header = request.headers.get("stripe-signature")
    try:
        res = billing_service.process_webhook(
            raw_body=raw_body,
            signature_header=sig_header,
        )
    except StripeSignatureError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except (StripeConfigurationError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    return StripeWebhookAckResponse(
        event_id=res.event_id,
        event_type=res.event_type,
        handled=res.handled,
        credits_granted=res.credits_granted,
        updated_plan_tier=res.updated_plan_tier,
    )


@router.get("/team/members", response_model=list[TeamMemberRead])
def list_agency_team_members(
    ctx: TenantAuthContext = Depends(require_plan("agency")),
    agency_service: AgencyManagementService = Depends(get_saas_agency_service),
) -> list[TeamMemberRead]:
    rows = agency_service.list_team_members(tenant_id=ctx.tenant_id)
    return [
        TeamMemberRead(
            id=u.id,
            email=u.email,
            full_name=u.full_name,
            role=u.role,  # type: ignore[arg-type]
            is_active=u.is_active,
            created_at=u.created_at,
        )
        for u in rows
    ]


@router.post(
    "/team/members",
    response_model=TeamMemberRead,
    status_code=status.HTTP_201_CREATED,
)
def add_agency_team_member(
    payload: TeamMemberCreateRequest,
    ctx: TenantAuthContext = Depends(require_plan("agency")),
    agency_service: AgencyManagementService = Depends(get_saas_agency_service),
) -> TeamMemberRead:
    try:
        u = agency_service.add_team_member(
            tenant_id=ctx.tenant_id,
            acting_role=ctx.role,
            email=payload.email,
            full_name=payload.full_name,
            password=payload.password,
            role=payload.role,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except AuthConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except (AuthError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    return TeamMemberRead(
        id=u.id,
        email=u.email,
        full_name=u.full_name,
        role=u.role,  # type: ignore[arg-type]
        is_active=u.is_active,
        created_at=u.created_at,
    )


@router.delete("/team/members/{member_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_agency_team_member(
    member_id: uuid.UUID,
    ctx: TenantAuthContext = Depends(require_plan("agency")),
    agency_service: AgencyManagementService = Depends(get_saas_agency_service),
) -> Response:
    try:
        agency_service.remove_team_member(
            tenant_id=ctx.tenant_id,
            acting_user_id=ctx.user_id,
            acting_role=ctx.role,
            target_user_id=member_id,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/api-keys", response_model=list[ApiKeyRead])
def list_agency_api_keys(
    ctx: TenantAuthContext = Depends(require_plan("agency")),
    agency_service: AgencyManagementService = Depends(get_saas_agency_service),
) -> list[ApiKeyRead]:
    rows = agency_service.list_api_keys(tenant_id=ctx.tenant_id)
    return [
        ApiKeyRead(
            id=r.id,
            name=r.name,
            key_prefix=r.key_prefix,
            last_used_at=r.last_used_at,
            created_at=r.created_at,
        )
        for r in rows
    ]


@router.post(
    "/api-keys",
    response_model=ApiKeyCreatedResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_agency_api_key(
    payload: ApiKeyCreateRequest,
    ctx: TenantAuthContext = Depends(require_plan("agency")),
    agency_service: AgencyManagementService = Depends(get_saas_agency_service),
) -> ApiKeyCreatedResponse:
    try:
        created = agency_service.create_api_key(
            tenant_id=ctx.tenant_id,
            acting_user_id=ctx.user_id,
            acting_role=ctx.role,
            name=payload.name,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    r = created.key_record
    return ApiKeyCreatedResponse(
        api_key=ApiKeyRead(
            id=r.id,
            name=r.name,
            key_prefix=r.key_prefix,
            last_used_at=r.last_used_at,
            created_at=r.created_at,
        ),
        plaintext_key=created.plaintext_key,
    )


@router.delete("/api-keys/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_agency_api_key(
    key_id: uuid.UUID,
    ctx: TenantAuthContext = Depends(require_plan("agency")),
    agency_service: AgencyManagementService = Depends(get_saas_agency_service),
) -> Response:
    try:
        agency_service.revoke_api_key(
            tenant_id=ctx.tenant_id,
            acting_role=ctx.role,
            key_id=key_id,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/webhooks", response_model=list[WebhookEndpointRead])
def list_agency_webhooks(
    ctx: TenantAuthContext = Depends(require_plan("agency")),
    agency_service: AgencyManagementService = Depends(get_saas_agency_service),
) -> list[WebhookEndpointRead]:
    rows = agency_service.list_webhook_endpoints(tenant_id=ctx.tenant_id)
    return [
        WebhookEndpointRead(
            id=r.id,
            target_url=r.target_url,
            events=list(r.events or []),
            is_active=r.is_active,
            last_triggered_at=r.last_triggered_at,
            last_error=r.last_error,
            created_at=r.created_at,
        )
        for r in rows
    ]


@router.post(
    "/webhooks",
    response_model=WebhookEndpointCreatedResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_agency_webhook(
    payload: WebhookEndpointCreateRequest,
    ctx: TenantAuthContext = Depends(require_plan("agency")),
    agency_service: AgencyManagementService = Depends(get_saas_agency_service),
) -> WebhookEndpointCreatedResponse:
    try:
        created = agency_service.create_webhook_endpoint(
            tenant_id=ctx.tenant_id,
            acting_role=ctx.role,
            target_url=payload.target_url,
            events=payload.events,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    r = created.endpoint
    return WebhookEndpointCreatedResponse(
        webhook=WebhookEndpointRead(
            id=r.id,
            target_url=r.target_url,
            events=list(r.events or []),
            is_active=r.is_active,
            last_triggered_at=r.last_triggered_at,
            last_error=r.last_error,
            created_at=r.created_at,
        ),
        signing_secret=created.plaintext_signing_secret,
    )


@router.delete("/webhooks/{webhook_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_agency_webhook(
    webhook_id: uuid.UUID,
    ctx: TenantAuthContext = Depends(require_plan("agency")),
    agency_service: AgencyManagementService = Depends(get_saas_agency_service),
) -> Response:
    try:
        agency_service.delete_webhook_endpoint(
            tenant_id=ctx.tenant_id,
            acting_role=ctx.role,
            webhook_id=webhook_id,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
