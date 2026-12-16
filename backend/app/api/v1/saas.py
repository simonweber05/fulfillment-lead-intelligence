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
from app.db.session import get_db
from app.discovery.base import DiscoveryProviderError
from app.dtos.icp_profiles import IcpProfileConfig
from app.dtos.saas import (
    AdminGrantCreditsRequest,
    AdminUpdatePlanRequest,
    CreditLedgerEntryRead,
    CreditLedgerOverviewResponse,
    GdprOptOutRequest,
    GdprOptOutResponse,
    SaasDomainLookupRequest,
    SaasDomainLookupResponse,
    SaasLoginRequest,
    SaasNicheDiscoveryRequest,
    SaasNicheDiscoveryResponse,
    SaasRegisterRequest,
    SaasShopListResponse,
    SaasShopOverlayUpdateRequest,
    SaasShopRead,
    SaasShopUnlockResponse,
    TenantIcpUpdateResponse,
    TenantListAddItemRequest,
    TenantListCreateRequest,
    TenantListDetailRead,
    TenantListRead,
    TenantMeRead,
)
from app.saas.auth_service import (
    SAAS_SESSION_COOKIE_NAME,
    SaasAuthService,
    TenantAuthContext,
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
        if ctx.plan_tier not in allowed_set:
            plans_label = " / ".join(allowed_plans)
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"Plan-Upgrade erforderlich: Aktueller Plan '{ctx.plan_tier}', "
                    f"benötigt: {plans_label}."
                ),
            )
        return ctx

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
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: TenantAuthContext = Depends(get_current_tenant_context),
    shop_service: TenantShopService = Depends(get_saas_shop_service),
) -> SaasShopListResponse:
    return shop_service.list_shops_for_tenant(
        tenant_id=ctx.tenant_id,
        plan_tier=ctx.plan_tier,
        search=search,
        country_code=country_code,
        shop_system=shop_system,
        ecommerce_only=ecommerce_only,
        min_traffic=min_traffic,
        unlocked_only=unlocked_only,
        exclude_blacklisted=exclude_blacklisted,
        limit=limit,
        offset=offset,
    )


@router.get("/shops/export/csv")
def export_unlocked_shops_csv(
    delimiter: Literal[",", ";"] = Query(default=","),
    limit: int = Query(default=2000, ge=1, le=10000),
    ctx: TenantAuthContext = Depends(require_plan("pro", "agency")),
    shop_service: TenantShopService = Depends(get_saas_shop_service),
) -> Response:
    csv_body = shop_service.export_unlocked_shops_csv(
        tenant_id=ctx.tenant_id,
        plan_tier=ctx.plan_tier,
        delimiter=delimiter,
        limit=limit,
    )
    return Response(
        content=csv_body,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="unlocked_leads.csv"'},
    )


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
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/shops/{shop_id}/unlock", response_model=SaasShopUnlockResponse)
async def unlock_saas_shop(
    shop_id: uuid.UUID,
    ctx: TenantAuthContext = Depends(require_plan("pro", "agency")),
    credit_service: CreditLedgerService = Depends(get_saas_credit_service),
    shop_service: TenantShopService = Depends(get_saas_shop_service),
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
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


# ============================================================================
# 3. Individuelles ICP-Scoring & Credit-Ledger
# ============================================================================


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
