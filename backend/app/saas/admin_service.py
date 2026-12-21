from datetime import datetime, timedelta, timezone
from decimal import Decimal
import uuid

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.crawler.safe_client import SafeHttpClient
from app.db.models.saas_models import GlobalSearchCache, GlobalShop
from app.db.rls import admin_list_tenants_directory
from app.discovery.query_engine import (
    compute_query_hash,
    estimate_dataforseo_cost_usd,
    generate_campaign_specs,
)
from app.dtos.saas import (
    AdminBatchCrawlResponse,
    AdminCampaignLaunchResponse,
    AdminCampaignPreviewResponse,
    AdminCampaignRequest,
    AdminSearchCacheRead,
    AdminShopQualificationUpdateRequest,
    AdminTenantRead,
)
from app.saas.crawler_enrichment import GlobalShopCrawlerEnricher
from app.saas.domain_utils import DEFAULT_CACHE_TTL_DAYS
from app.saas.scoring_service import TenantScoringService
from app.workers.queue import RedisJobQueue


class SaasSystemAdminService:
    """
    System-Admin-Operationen auf dem 3-Ebenen-SaaS-Schema:
    - Mandantenverzeichnis (via DB-geschützter SECURITY DEFINER Funktion admin_list_tenants_summary)
    - Kampagnen-Vorschau & Start in den geteilten 30-Tage-Cache (global_shops + global_search_cache)
    - Batch-Crawling unanalysierter/veralteter global_shops
    - Einzel-Shop Re-Crawl & Manuelle Daten-Korrektur (Bestellungen, SKUs, Fulfillment-Status)
    """

    def __init__(
        self,
        db: Session,
        *,
        http_client: SafeHttpClient | None = None,
        job_queue: RedisJobQueue | None = None,
    ) -> None:
        self._db = db
        self._http_client = http_client
        self._queue = job_queue

    def list_tenants(self, *, acting_admin_tenant_id: uuid.UUID) -> list[AdminTenantRead]:
        rows = admin_list_tenants_directory(
            self._db,
            acting_admin_tenant_id=acting_admin_tenant_id,
        )
        return [
            AdminTenantRead(
                tenant_id=r.tenant_id,
                tenant_name=r.tenant_name,
                plan_tier=r.plan_tier,  # type: ignore[arg-type]
                credit_balance=r.credit_balance,
                daily_live_search_limit=r.daily_live_search_limit,
                is_system_admin=r.is_system_admin,
                owner_email=r.owner_email,
                users_count=r.users_count,
                unlocked_shops_count=r.unlocked_shops_count,
                created_at=r.created_at,
            )
            for r in rows
        ]

    def preview_campaign(
        self,
        payload: AdminCampaignRequest,
    ) -> AdminCampaignPreviewResponse:
        specs = generate_campaign_specs(
            categories=payload.categories,
            regions=payload.regions,
            intents=payload.intents,
            country_code=payload.country_code,
            language_code=payload.language_code,
        )
        now = datetime.now(timezone.utc)
        hashes_map = {
            compute_query_hash(
                provider_code=payload.provider_code,
                query_text=s.query_text,
                country_code=s.country_code,
                language_code=s.language_code,
                search_engine="google",
            ): s.query_text
            for s in specs
        }

        fresh_hashes: set[str] = set()
        if payload.skip_already_run and hashes_map:
            fresh_hashes = set(
                self._db.execute(
                    select(GlobalSearchCache.query_hash).where(
                        GlobalSearchCache.query_hash.in_(list(hashes_map.keys())),
                        GlobalSearchCache.expires_at > now,
                    )
                )
                .scalars()
                .all()
            )

        to_run = [
            q_text
            for q_hash, q_text in hashes_map.items()
            if not (payload.skip_already_run and q_hash in fresh_hashes)
        ]
        skipped = len(specs) - len(to_run)
        cost = (
            Decimal("0.0000")
            if payload.provider_code == "mock"
            else estimate_dataforseo_cost_usd(
                query_count=len(to_run),
                depth=payload.depth,
            )
        )

        return AdminCampaignPreviewResponse(
            total_generated=len(specs),
            already_run_skipped=skipped,
            queries_to_run=len(to_run),
            depth=payload.depth,
            estimated_max_results=len(to_run) * payload.depth,
            estimated_cost_usd=cost,
            sample_queries=to_run[:8],
        )

    async def launch_campaign(
        self,
        *,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        payload: AdminCampaignRequest,
    ) -> AdminCampaignLaunchResponse:
        if self._queue is None:
            raise RuntimeError("Job-Queue ist nicht initialisiert.")

        specs = generate_campaign_specs(
            categories=payload.categories,
            regions=payload.regions,
            intents=payload.intents,
            country_code=payload.country_code,
            language_code=payload.language_code,
        )
        now = datetime.now(timezone.utc)
        hash_to_spec = {
            compute_query_hash(
                provider_code=payload.provider_code,
                query_text=s.query_text,
                country_code=s.country_code,
                language_code=s.language_code,
                search_engine="google",
            ): s
            for s in specs
        }

        fresh_hashes: set[str] = set()
        if payload.skip_already_run and hash_to_spec:
            fresh_hashes = set(
                self._db.execute(
                    select(GlobalSearchCache.query_hash).where(
                        GlobalSearchCache.query_hash.in_(list(hash_to_spec.keys())),
                        GlobalSearchCache.expires_at > now,
                    )
                )
                .scalars()
                .all()
            )

        job_ids: list[str] = []
        skipped = 0
        for q_hash, spec in hash_to_spec.items():
            if payload.skip_already_run and q_hash in fresh_hashes:
                skipped += 1
                continue

            rec, created = await self._queue.enqueue(
                "saas.discover_niche",
                {
                    "tenant_id": str(tenant_id),
                    "user_id": str(user_id),
                    "provider_code": payload.provider_code,
                    "query_text": spec.query_text,
                    "country_code": spec.country_code,
                    "language_code": spec.language_code,
                    "depth": payload.depth,
                    "auto_enrich": payload.auto_enrich,
                },
                idempotency_key=f"saas_discover:{q_hash}",
                max_attempts=settings.worker_max_job_attempts,
            )
            if created:
                job_ids.append(str(rec.job_id))

        return AdminCampaignLaunchResponse(
            queries_enqueued=len(job_ids),
            already_run_skipped=skipped,
            depth=payload.depth,
            job_ids=job_ids,
        )

    def list_search_cache_history(self, *, limit: int = 100) -> list[AdminSearchCacheRead]:
        rows = (
            self._db.execute(
                select(GlobalSearchCache)
                .order_by(GlobalSearchCache.fetched_at.desc())
                .limit(limit)
            )
            .scalars()
            .all()
        )
        return [
            AdminSearchCacheRead(
                id=r.id,
                query_text=r.query_text,
                country_code=r.country_code,
                depth=r.depth,
                results_count=r.results_count,
                request_cost_usd=r.request_cost_usd,
                fetched_at=r.fetched_at,
                expires_at=r.expires_at,
            )
            for r in rows
        ]

    async def enqueue_unanalyzed_shops(
        self,
        *,
        limit: int = 50,
        max_subpages: int = 3,
        include_stale: bool = True,
    ) -> AdminBatchCrawlResponse:
        if self._queue is None:
            raise RuntimeError("Job-Queue ist nicht initialisiert.")

        now = datetime.now(timezone.utc)
        stale_cutoff = now - timedelta(days=DEFAULT_CACHE_TTL_DAYS)
        cond = (
            or_(
                GlobalShop.crawler_fetched_at.is_(None),
                GlobalShop.crawler_fetched_at < stale_cutoff,
            )
            if include_stale
            else GlobalShop.crawler_fetched_at.is_(None)
        )

        candidates = list(
            self._db.execute(
                select(GlobalShop.id)
                .where(cond)
                .order_by(GlobalShop.crawler_fetched_at.asc().nullsfirst())
                .limit(limit)
            )
            .scalars()
            .all()
        )
        enqueued = 0
        already_queued = 0
        for shop_id in candidates:
            _, created = await self._queue.enqueue(
                "saas.refresh_shop_crawler",
                {"shop_id": str(shop_id), "max_subpages": max_subpages},
                idempotency_key=f"saas_crawl_shop:{shop_id}",
                max_attempts=settings.worker_max_job_attempts,
            )
            if created:
                enqueued += 1
            else:
                already_queued += 1

        return AdminBatchCrawlResponse(
            candidate_shops=len(candidates),
            enqueued_count=enqueued,
            already_queued_count=already_queued,
        )

    async def recrawl_single_shop(
        self,
        *,
        tenant_id: uuid.UUID,
        shop_id: uuid.UUID,
        max_subpages: int = 3,
    ) -> None:
        shop = self._db.get(GlobalShop, shop_id)
        if shop is None:
            raise LookupError(f"Shop {shop_id} nicht gefunden.")

        enricher = GlobalShopCrawlerEnricher(self._db, http_client=self._http_client)
        await enricher.enrich_shop(shop_id, max_subpages=max_subpages)
        scoring = TenantScoringService(self._db)
        scoring.score_shop_for_tenant(tenant_id=tenant_id, shop_id=shop_id)

    def update_shop_qualification(
        self,
        *,
        tenant_id: uuid.UUID,
        shop_id: uuid.UUID,
        payload: AdminShopQualificationUpdateRequest,
    ) -> None:
        shop = self._db.get(GlobalShop, shop_id)
        if shop is None:
            raise LookupError(f"Shop {shop_id} nicht gefunden.")

        now = datetime.now(timezone.utc)
        fs = dict(shop.fulfillment_signals or {})

        if payload.company_name is not None:
            shop.company_name = payload.company_name.strip() or None
        if payload.postal_code is not None:
            shop.postal_code = payload.postal_code.strip() or None
        if payload.city is not None:
            shop.city = payload.city.strip() or None
        if payload.shop_system is not None:
            clean_sys = payload.shop_system.strip().lower() or None
            shop.shop_system = clean_sys
            tech = dict(shop.tech_stack or {})
            if clean_sys:
                tech["shop_system"] = clean_sys
            shop.tech_stack = tech
            if clean_sys:
                shop.is_ecommerce_shop = True

        if payload.estimated_monthly_orders is not None:
            fs["estimated_monthly_orders"] = payload.estimated_monthly_orders
            fs["monthly_order_evidence_type"] = "verified"
            orders = payload.estimated_monthly_orders
            if orders < 500:
                fs["monthly_order_range"] = "under_500"
            elif orders <= 1500:
                fs["monthly_order_range"] = "500_1500"
            elif orders <= 4000:
                fs["monthly_order_range"] = "1500_4000"
            else:
                fs["monthly_order_range"] = "4000_plus"
        elif payload.monthly_order_range is not None:
            fs["monthly_order_range"] = payload.monthly_order_range
            if payload.monthly_order_range != "unknown":
                fs["monthly_order_evidence_type"] = "verified"

        if payload.estimated_sku_count is not None:
            fs["estimated_sku_count"] = payload.estimated_sku_count
            fs["sku_count_evidence_type"] = "verified"
            skus = payload.estimated_sku_count
            if skus <= 25:
                fs["estimated_sku_bucket"] = "micro_1_25"
            elif skus <= 250:
                fs["estimated_sku_bucket"] = "small_26_250"
            elif skus <= 2500:
                fs["estimated_sku_bucket"] = "medium_251_2500"
            else:
                fs["estimated_sku_bucket"] = "large_2500_plus"

        if payload.fulfillment_status is not None:
            fs["fulfillment_status"] = payload.fulfillment_status
            if payload.fulfillment_status != "unknown":
                fs["fulfillment_status_evidence_type"] = "verified"

        shop.fulfillment_signals = fs
        shop.updated_at = now
        self._db.commit()

        scoring = TenantScoringService(self._db)
        scoring.score_shop_for_tenant(tenant_id=tenant_id, shop_id=shop_id)
