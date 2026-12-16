from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging
from typing import Literal
import uuid

from redis.asyncio import Redis
from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.config import settings
from app.crawler.safe_client import SafeHttpClient
from app.db.models.saas_models import (
    FREE_PLAN_DAILY_LIVE_SEARCH_LIMIT,
    GlobalSearchCache,
    GlobalShop,
    Tenant,
    TenantLiveSearchLog,
)
from app.db.rls import bind_session_rls_context, clear_session_rls_context
from app.discovery.base import DiscoveryProvider, DiscoveryProviderError, DiscoveryRequest
from app.discovery.providers.dataforseo import DataForSEOAdapter
from app.discovery.query_engine import compute_query_hash, normalize_query_text
from app.saas.crawler_enrichment import GlobalShopCrawlerEnricher
from app.saas.domain_utils import (
    DEFAULT_CACHE_TTL_DAYS,
    is_timestamp_fresh,
    normalize_shop_domain,
)
from app.workers.queue import RedisJobQueue

logger = logging.getLogger("fli.saas.cache")

LIVE_SEARCH_WINDOW_HOURS = 24

CacheStatusLiteral = Literal[
    "hit",
    "stale_revalidating",
    "refreshed",
    "cold_miss_fetched",
    "cold_miss_queued",
    "cache_only",
]


class LiveDiscoveryQuotaExceededError(PermissionError):
    """
    Wird ausgelöst, wenn ein Mandant (insb. Free-Plan: max. 3 Live-Cache-Miss-Suchen / 24h)
    sein Live-Discovery-Tageskontingent ausgeschöpft hat.
    """

    def __init__(
        self,
        *,
        limit: int,
        used: int,
        retry_after_seconds: int,
        plan_tier: str,
    ) -> None:
        self.limit = limit
        self.used = used
        self.retry_after_seconds = max(1, retry_after_seconds)
        self.plan_tier = plan_tier
        super().__init__(
            f"Tageslimit für Live-Suchen erreicht ({used}/{limit} in 24h im '{plan_tier}'-Plan). "
            f"Die Suche im bestehenden Shop-Cache steht weiterhin unbegrenzt zur Verfügung."
        )


@dataclass(frozen=True)
class DomainLookupResult:
    shop: GlobalShop
    cache_status: CacheStatusLiteral
    enqueued_refresh_job_id: uuid.UUID | None = None


@dataclass(frozen=True)
class NicheDiscoveryResult:
    query_text: str
    query_hash: str
    cache_status: CacheStatusLiteral
    shops: list[GlobalShop]
    quota_consumed: bool
    remaining_live_searches_24h: int
    enqueued_crawler_jobs: int = 0


def build_platform_serp_provider() -> DiscoveryProvider:
    """
    Erzeugt den DataForSEO SERP-Provider ausschließlich mit zentralen
    SaaS-Plattform-Credentials aus den Umgebungsvariablen (kein User-BYOK).
    """
    return DataForSEOAdapter(
        login=settings.dataforseo_login,
        password=settings.dataforseo_password,
        base_url=settings.dataforseo_base_url,
        timeout_seconds=settings.dataforseo_timeout_seconds,
        max_retries=settings.dataforseo_max_retries,
    )


class OnDemandCacheService:
    """
    Geteilter 30-Tage-On-Demand-Cache für Domains und Nischen-Suchen:
    - Unbegrenzte Suche & Filterung im bestehenden global_shops-Cache für alle Pläne (0,00 €).
    - DataForSEO SERP API wird nur bei Cache-Miss oder Ablauf der 30-Tage-TTL ausgelöst.
    - Harter 'Denial of Wallet'-Schutz für Free-Tenants (max. 3 Live-Cache-Miss-Suchen pro 24h).
    - Redis-Singleflight-Locks verhindern parallele Doppel-Abfragen (Cache Stampede).
    """

    def __init__(
        self,
        db: Session,
        *,
        serp_provider: DiscoveryProvider | None = None,
        http_client: SafeHttpClient | None = None,
        redis_client: Redis | None = None,
        job_queue: RedisJobQueue | None = None,
        ttl_days: int = DEFAULT_CACHE_TTL_DAYS,
    ) -> None:
        self._db = db
        self._serp_provider = serp_provider or build_platform_serp_provider()
        self._http_client = http_client
        self._redis = redis_client
        self._queue = job_queue
        self._ttl_days = ttl_days

    def search_cached_shops(
        self,
        *,
        search: str | None = None,
        country_code: str | None = None,
        shop_system: str | None = None,
        ecommerce_only: bool = False,
        min_traffic: int | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[GlobalShop], int]:
        """
        Durchsucht ausschließlich den vorhandenen global_shops-Cache (0 € API-Kosten,
        unbegrenzt für Free/Pro/Agency).
        """
        filters = []
        if search and search.strip():
            term = f"%{search.strip()}%"
            filters.append(
                or_(
                    GlobalShop.domain.ilike(term),
                    GlobalShop.company_name.ilike(term),
                    GlobalShop.city.ilike(term),
                )
            )
        if country_code and country_code.strip():
            filters.append(GlobalShop.country_code == country_code.strip().upper())
        if shop_system and shop_system.strip():
            filters.append(GlobalShop.shop_system == shop_system.strip().lower())
        if ecommerce_only:
            filters.append(GlobalShop.is_ecommerce_shop.is_(True))
        if min_traffic is not None:
            filters.append(GlobalShop.traffic_estimate >= min_traffic)

        count_stmt = select(func.count(GlobalShop.id))
        list_stmt = select(GlobalShop)
        if filters:
            count_stmt = count_stmt.where(*filters)
            list_stmt = list_stmt.where(*filters)

        total = int(self._db.execute(count_stmt).scalar_one())
        rows = list(
            self._db.execute(
                list_stmt.order_by(
                    GlobalShop.traffic_estimate.desc().nullslast(),
                    GlobalShop.updated_at.desc(),
                )
                .limit(limit)
                .offset(offset)
            )
            .scalars()
            .all()
        )
        return rows, total

    async def _try_acquire_singleflight(self, key: str, *, ttl_seconds: int = 90) -> bool:
        if self._redis is None:
            return True
        acquired = await self._redis.set(
            f"fli:saas:lock:{key}",
            str(uuid.uuid4()),
            nx=True,
            ex=ttl_seconds,
        )
        return bool(acquired)

    async def _release_singleflight(self, key: str) -> None:
        if self._redis is None:
            return
        await self._redis.delete(f"fli:saas:lock:{key}")

    def _upsert_shop_stub(
        self,
        *,
        domain: str,
        canonical_url: str,
        platform_hint: str | None,
        country_code: str | None = None,
        raw_dataforseo_payload: dict | None = None,
        dataforseo_fetched_at: datetime | None = None,
        now: datetime,
    ) -> GlobalShop:
        insert_values: dict[str, object] = {
            "domain": domain,
            "canonical_url": canonical_url,
            "shop_system": platform_hint,
            "country_code": country_code,
            "created_at": now,
            "updated_at": now,
        }
        if raw_dataforseo_payload is not None:
            insert_values["raw_dataforseo_payload"] = raw_dataforseo_payload
        if dataforseo_fetched_at is not None:
            insert_values["dataforseo_fetched_at"] = dataforseo_fetched_at

        update_values: dict[str, object] = {"updated_at": now}
        if raw_dataforseo_payload is not None:
            update_values["raw_dataforseo_payload"] = raw_dataforseo_payload
        if dataforseo_fetched_at is not None:
            update_values["dataforseo_fetched_at"] = dataforseo_fetched_at

        stmt = (
            pg_insert(GlobalShop)
            .values(**insert_values)
            .on_conflict_do_update(
                index_elements=[GlobalShop.domain],
                set_=update_values,
            )
            .returning(GlobalShop.id)
        )
        shop_id = self._db.execute(stmt).scalar_one()
        self._db.flush()
        shop = self._db.get(GlobalShop, shop_id)
        assert shop is not None
        return shop

    async def lookup_or_fetch_domain(
        self,
        raw_domain_or_url: str,
        *,
        prefer_async_refresh: bool = True,
        max_subpages: int = 3,
    ) -> DomainLookupResult:
        """
        Prüft für eine konkrete Domain zuerst global_shops (30-Tage-TTL).
        Nutzt bei Bedarf den eigenen 0-€-Crawler (kein DataForSEO-Call!).
        """
        norm = normalize_shop_domain(raw_domain_or_url)
        now = datetime.now(timezone.utc)

        shop = self._db.execute(
            select(GlobalShop).where(GlobalShop.domain == norm.domain)
        ).scalar_one_or_none()

        if shop is not None and is_timestamp_fresh(
            shop.crawler_fetched_at,
            now=now,
            ttl_days=self._ttl_days,
        ):
            return DomainLookupResult(shop=shop, cache_status="hit")

        was_existing = shop is not None
        if shop is None:
            shop = self._upsert_shop_stub(
                domain=norm.domain,
                canonical_url=norm.canonical_url,
                platform_hint=norm.platform_hint,
                now=now,
            )
            self._db.commit()
            self._db.refresh(shop)

        if prefer_async_refresh and self._queue is not None:
            job_id: uuid.UUID | None = None
            if await self._try_acquire_singleflight(f"crawl:{norm.domain}", ttl_seconds=120):
                record, _ = await self._queue.enqueue(
                    "saas.refresh_shop_crawler",
                    {"shop_id": str(shop.id), "max_subpages": max_subpages},
                    idempotency_key=f"saas_crawl_shop:{shop.id}",
                    max_attempts=settings.worker_max_job_attempts,
                )
                job_id = record.job_id
            return DomainLookupResult(
                shop=shop,
                cache_status="stale_revalidating" if was_existing else "cold_miss_queued",
                enqueued_refresh_job_id=job_id,
            )

        lock_key = f"crawl:{norm.domain}"
        acquired = await self._try_acquire_singleflight(lock_key, ttl_seconds=120)
        try:
            if acquired:
                enricher = GlobalShopCrawlerEnricher(
                    self._db,
                    http_client=self._http_client,
                )
                await enricher.enrich_shop(shop.id, max_subpages=max_subpages)
                self._db.refresh(shop)
        finally:
            if acquired:
                await self._release_singleflight(lock_key)

        return DomainLookupResult(
            shop=shop,
            cache_status="refreshed" if was_existing else "cold_miss_fetched",
        )

    def get_remaining_live_searches_24h(
        self,
        tenant_id: uuid.UUID,
        *,
        now: datetime | None = None,
    ) -> tuple[int, int, str]:
        """Gibt (remaining, effective_limit, plan_tier) für das rollierende 24h-Fenster zurück."""
        ref_now = now or datetime.now(timezone.utc)
        window_start = ref_now - timedelta(hours=LIVE_SEARCH_WINDOW_HOURS)

        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            tenant = self._db.execute(
                select(Tenant).where(Tenant.id == tenant_id)
            ).scalar_one_or_none()
            if tenant is None:
                raise LookupError(f"Tenant {tenant_id} nicht gefunden.")

            effective_limit = self._effective_live_search_limit(tenant)
            used = int(
                self._db.execute(
                    select(func.count(TenantLiveSearchLog.id)).where(
                        TenantLiveSearchLog.tenant_id == tenant_id,
                        TenantLiveSearchLog.created_at > window_start,
                    )
                ).scalar_one()
            )
            return max(0, effective_limit - used), effective_limit, tenant.plan_tier
        finally:
            clear_session_rls_context(self._db)

    @staticmethod
    def _effective_live_search_limit(tenant: Tenant) -> int:
        if tenant.plan_tier == "free":
            return min(tenant.daily_live_search_limit, FREE_PLAN_DAILY_LIVE_SEARCH_LIMIT)
        return tenant.daily_live_search_limit

    def _reserve_live_search_slot(
        self,
        *,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID | None,
        query_hash: str,
        query_text: str,
        now: datetime,
    ) -> tuple[uuid.UUID, int]:
        """
        Prüft und reserviert atomar unter Row-Lock (SELECT ... FOR UPDATE auf tenants)
        einen Live-Cache-Miss-Suchslot im 24h-Fenster.
        """
        window_start = now - timedelta(hours=LIVE_SEARCH_WINDOW_HOURS)
        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            tenant = self._db.execute(
                select(Tenant).where(Tenant.id == tenant_id).with_for_update()
            ).scalar_one_or_none()
            if tenant is None:
                raise LookupError(f"Tenant {tenant_id} nicht gefunden.")

            effective_limit = self._effective_live_search_limit(tenant)
            recent_logs = list(
                self._db.execute(
                    select(TenantLiveSearchLog.created_at)
                    .where(
                        TenantLiveSearchLog.tenant_id == tenant_id,
                        TenantLiveSearchLog.created_at > window_start,
                    )
                    .order_by(TenantLiveSearchLog.created_at.asc())
                )
                .scalars()
                .all()
            )
            used = len(recent_logs)
            if used >= effective_limit:
                oldest = recent_logs[0] if recent_logs else now
                retry_after = int(
                    max(
                        60.0,
                        (oldest + timedelta(hours=LIVE_SEARCH_WINDOW_HOURS) - now).total_seconds(),
                    )
                )
                self._db.rollback()
                raise LiveDiscoveryQuotaExceededError(
                    limit=effective_limit,
                    used=used,
                    retry_after_seconds=retry_after,
                    plan_tier=tenant.plan_tier,
                )

            log_row = TenantLiveSearchLog(
                tenant_id=tenant_id,
                user_id=user_id,
                query_hash=query_hash,
                query_text=query_text,
                created_at=now,
            )
            self._db.add(log_row)
            self._db.commit()
            remaining = max(0, effective_limit - (used + 1))
            return log_row.id, remaining
        finally:
            clear_session_rls_context(self._db)

    def _release_reserved_live_search_slot(
        self,
        *,
        tenant_id: uuid.UUID,
        log_id: uuid.UUID,
    ) -> None:
        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            row = self._db.get(TenantLiveSearchLog, log_id)
            if row is not None:
                self._db.delete(row)
                self._db.commit()
        finally:
            clear_session_rls_context(self._db)

    def _load_cached_shops_in_order(self, raw_shop_ids: list) -> list[GlobalShop]:
        parsed_ids: list[uuid.UUID] = []
        for raw_id in raw_shop_ids:
            try:
                parsed_ids.append(uuid.UUID(str(raw_id)))
            except (TypeError, ValueError):
                continue
        if not parsed_ids:
            return []

        rows = (
            self._db.execute(
                select(GlobalShop).where(GlobalShop.id.in_(parsed_ids))
            )
            .scalars()
            .all()
        )
        by_id = {s.id: s for s in rows}
        return [by_id[sid] for sid in parsed_ids if sid in by_id]

    async def discover_niche_shops(
        self,
        *,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID | None = None,
        query_text: str,
        country_code: str = "DE",
        language_code: str = "de",
        depth: int = 10,
        allow_live_discovery: bool = True,
        enqueue_crawler_enrichment: bool = True,
    ) -> NicheDiscoveryResult:
        """
        Sucht Shops zu einer Nische/Suchanfrage im geteilten 30-Tage-Cache:
        1. Cache-Hit (< 30 Tage): 0 € Kosten, kein Abzug vom 3/24h Free-Kontingent.
        2. Cache-Miss / > 30 Tage: Prüft Tenant-Tageslimit (Free max. 3/24h), ruft
           einmalig DataForSEO SERP ab, speichert in global_shops + global_search_cache
           und reiht veraltete/neue Shops für den 0-€-Crawler ein.
        """
        clean_query = normalize_query_text(query_text)
        clean_country = country_code.strip().upper()
        clean_lang = language_code.strip().lower()
        q_hash = compute_query_hash(
            provider_code=self._serp_provider.provider_code,
            query_text=clean_query,
            country_code=clean_country,
            language_code=clean_lang,
            search_engine="google",
        )
        now = datetime.now(timezone.utc)

        cached = self._db.execute(
            select(GlobalSearchCache).where(GlobalSearchCache.query_hash == q_hash)
        ).scalar_one_or_none()

        if cached is not None and cached.expires_at > now:
            shops = self._load_cached_shops_in_order(cached.result_shop_ids)
            remaining, _, _ = self.get_remaining_live_searches_24h(tenant_id, now=now)
            return NicheDiscoveryResult(
                query_text=clean_query,
                query_hash=q_hash,
                cache_status="hit",
                shops=shops,
                quota_consumed=False,
                remaining_live_searches_24h=remaining,
            )

        if not allow_live_discovery:
            local_shops, _ = self.search_cached_shops(
                search=clean_query,
                country_code=clean_country,
                limit=max(10, depth),
            )
            remaining, _, _ = self.get_remaining_live_searches_24h(tenant_id, now=now)
            return NicheDiscoveryResult(
                query_text=clean_query,
                query_hash=q_hash,
                cache_status="cache_only",
                shops=local_shops,
                quota_consumed=False,
                remaining_live_searches_24h=remaining,
            )

        lock_key = f"serp:{q_hash}"
        acquired = await self._try_acquire_singleflight(lock_key, ttl_seconds=90)
        if not acquired:
            # Paralleler Request aktualisiert denselben Query-Hash -> lokalen Bestand liefern
            fallback_shops = (
                self._load_cached_shops_in_order(cached.result_shop_ids)
                if cached is not None
                else self.search_cached_shops(search=clean_query, country_code=clean_country)[0]
            )
            remaining, _, _ = self.get_remaining_live_searches_24h(tenant_id, now=now)
            return NicheDiscoveryResult(
                query_text=clean_query,
                query_hash=q_hash,
                cache_status="stale_revalidating",
                shops=fallback_shops,
                quota_consumed=False,
                remaining_live_searches_24h=remaining,
            )

        try:
            log_id, remaining_after = self._reserve_live_search_slot(
                tenant_id=tenant_id,
                user_id=user_id,
                query_hash=q_hash,
                query_text=clean_query,
                now=now,
            )
            try:
                serp_resp = await self._serp_provider.search(
                    DiscoveryRequest(
                        query=clean_query,
                        country_code=clean_country,
                        language_code=clean_lang,
                        depth=depth,
                        search_engine="google",
                    )
                )
            except DiscoveryProviderError:
                self._release_reserved_live_search_slot(
                    tenant_id=tenant_id,
                    log_id=log_id,
                )
                raise

            fetched_at = datetime.now(timezone.utc)
            was_stale = cached is not None
            seen_domains: set[str] = set()
            ordered_shops: list[GlobalShop] = []

            for item in serp_resp.results:
                try:
                    norm = normalize_shop_domain(item.url)
                except ValueError:
                    continue
                if norm.domain in seen_domains:
                    continue
                seen_domains.add(norm.domain)

                shop = self._upsert_shop_stub(
                    domain=norm.domain,
                    canonical_url=norm.canonical_url,
                    platform_hint=norm.platform_hint,
                    country_code=clean_country,
                    raw_dataforseo_payload={
                        "query": clean_query,
                        "position": item.position,
                        "title": item.title,
                        "snippet": item.snippet,
                        "provider_metadata": item.provider_metadata,
                    },
                    dataforseo_fetched_at=fetched_at,
                    now=fetched_at,
                )
                ordered_shops.append(shop)

            shop_id_strings = [str(s.id) for s in ordered_shops]
            expires_at = fetched_at + timedelta(days=self._ttl_days)

            if cached is None:
                cached = GlobalSearchCache(
                    query_hash=q_hash,
                    query_text=clean_query,
                    country_code=clean_country,
                    language_code=clean_lang,
                    depth=depth,
                    result_shop_ids=shop_id_strings,
                    results_count=len(ordered_shops),
                    dataforseo_task_id=serp_resp.external_task_id,
                    request_cost_usd=serp_resp.request_cost,
                    fetched_at=fetched_at,
                    expires_at=expires_at,
                    created_at=fetched_at,
                )
                self._db.add(cached)
            else:
                cached.query_text = clean_query
                cached.country_code = clean_country
                cached.language_code = clean_lang
                cached.depth = depth
                cached.result_shop_ids = shop_id_strings
                cached.results_count = len(ordered_shops)
                cached.dataforseo_task_id = serp_resp.external_task_id
                cached.request_cost_usd = serp_resp.request_cost
                cached.fetched_at = fetched_at
                cached.expires_at = expires_at

            self._db.commit()

            enqueued_crawler_jobs = 0
            if enqueue_crawler_enrichment and self._queue is not None:
                for shop in ordered_shops:
                    if not is_timestamp_fresh(
                        shop.crawler_fetched_at,
                        now=fetched_at,
                        ttl_days=self._ttl_days,
                    ):
                        _, created = await self._queue.enqueue(
                            "saas.refresh_shop_crawler",
                            {"shop_id": str(shop.id), "max_subpages": 3},
                            idempotency_key=f"saas_crawl_shop:{shop.id}",
                            max_attempts=settings.worker_max_job_attempts,
                        )
                        if created:
                            enqueued_crawler_jobs += 1

            return NicheDiscoveryResult(
                query_text=clean_query,
                query_hash=q_hash,
                cache_status="refreshed" if was_stale else "cold_miss_fetched",
                shops=ordered_shops,
                quota_consumed=True,
                remaining_live_searches_24h=remaining_after,
                enqueued_crawler_jobs=enqueued_crawler_jobs,
            )
        finally:
            await self._release_singleflight(lock_key)
