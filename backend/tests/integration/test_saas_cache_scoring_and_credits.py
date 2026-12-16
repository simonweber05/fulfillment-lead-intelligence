import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import uuid

import pytest
from sqlalchemy import select, text

from app.auth.security import hash_password
from app.dtos.crawler import FetchResult
from app.db.models.saas_models import (
    GlobalContact,
    GlobalSearchCache,
    GlobalShop,
    Tenant,
    TenantUser,
    compute_contact_dedup_key,
)
from app.db.rls import rls_session
from app.db.session import SessionLocal
from app.discovery.base import (
    DiscoveryProviderError,
    DiscoveryRequest,
    DiscoveryResult,
    DiscoverySearchResponse,
)
from app.discovery.traffic_estimation import (
    BulkTrafficEstimationResponse,
    DomainTrafficEstimate,
)
from app.dtos.icp_profiles import IcpProfileConfig
from app.saas.cache_service import (
    LiveDiscoveryQuotaExceededError,
    OnDemandCacheService,
)
from app.saas.credit_service import (
    CreditLedgerService,
    InsufficientCreditsError,
    ShopUnlockBlockedError,
)
from app.saas.scoring_service import (
    PlanFeatureForbiddenError,
    TenantScoringService,
)


@pytest.fixture(autouse=True)
def clean_saas_tables() -> None:
    with SessionLocal() as db:
        db.execute(
            text(
                """
                TRUNCATE TABLE
                    public.tenant_list_items,
                    public.tenant_lists,
                    public.tenant_shop_profiles,
                    public.tenant_live_search_logs,
                    public.credit_ledger,
                    public.tenant_password_reset_tokens,
                    public.tenant_user_sessions,
                    public.users,
                    public.tenants,
                    public.global_search_cache,
                    public.global_contacts,
                    public.global_shops
                RESTART IDENTITY CASCADE;
                """
            )
        )
        db.commit()


def _create_tenant(
    *,
    name: str,
    email: str,
    plan_tier: str = "pro",
    daily_limit: int = 3,
) -> tuple[uuid.UUID, uuid.UUID]:
    tid = uuid.uuid4()
    uid = uuid.uuid4()
    now = datetime.now(timezone.utc)
    with rls_session(tid) as db:
        db.add(
            Tenant(
                id=tid,
                name=name,
                plan_tier=plan_tier,
                daily_live_search_limit=daily_limit,
                created_at=now,
                updated_at=now,
            )
        )
        db.flush()
        db.add(
            TenantUser(
                id=uid,
                tenant_id=tid,
                email=email,
                full_name=name,
                password_hash=hash_password("ValidPass-2026!"),
                role="owner",
                created_at=now,
                updated_at=now,
            )
        )
        db.commit()
    return tid, uid


class StubSerpProvider:
    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[str] = []
        self.fail = fail

    @property
    def provider_code(self) -> str:
        return "dataforseo"

    async def search(self, request: DiscoveryRequest) -> DiscoverySearchResponse:
        self.calls.append(request.query)
        if self.fail:
            raise DiscoveryProviderError(
                "Upstream Timeout",
                provider=self.provider_code,
                retryable=True,
            )
        slug = request.query.lower().split()[0]
        return DiscoverySearchResponse(
            provider=self.provider_code,
            external_task_id=f"task-{len(self.calls)}",
            results_received=2,
            request_cost=Decimal("0.002000"),
            cost_currency="USD",
            results=[
                DiscoveryResult(
                    url=f"https://www.{slug}-manufaktur.de/shop",
                    title=f"{slug.title()} Manufaktur",
                    snippet="Versand mit DHL",
                    position=1,
                    result_page=1,
                    provider=self.provider_code,
                ),
                DiscoveryResult(
                    url=f"https://{slug}-brand.myshopify.com/",
                    title=f"{slug.title()} Shopify",
                    snippet="Shopify Store",
                    position=2,
                    result_page=1,
                    provider=self.provider_code,
                ),
            ],
        )


class StubTrafficProvider:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    @property
    def provider_code(self) -> str:
        return "dataforseo_labs"

    async def estimate_bulk_traffic(
        self,
        domains: list[str],
        *,
        country_code: str = "DE",
        language_code: str = "de",
    ) -> BulkTrafficEstimationResponse:
        _ = (country_code, language_code)
        self.calls.append(list(domains))
        now = datetime.now(timezone.utc)
        return BulkTrafficEstimationResponse(
            estimates_by_domain={
                d: DomainTrafficEstimate(
                    domain=d,
                    monthly_organic_etv=24500,
                    monthly_paid_etv=500,
                    raw_metrics={"organic": {"etv": 24500}, "paid": {"etv": 500}},
                    fetched_at=now,
                )
                for d in domains
            },
            request_cost_usd=Decimal("0.001000"),
            external_task_id="labs-1",
        )


class StubSafeHttpClient:
    def __init__(self) -> None:
        self.fetched_urls: list[str] = []

    async def get_text(self, url: str, **_kwargs: object) -> FetchResult:
        self.fetched_urls.append(url)
        if url.endswith("/robots.txt"):
            return FetchResult(
                requested_url=url,
                final_url=url,
                status_code=200,
                content_type="text/plain",
                text="User-agent: *\nAllow: /\n",
                redirect_chain=[],
                duration_ms=5,
            )
        if "impressum" in url:
            html = """
            <html><head><title>Impressum:</title></head><body>
            <p>Angaben gemäß § 5 DDG: Alpen Snacks GmbH</p>
            <p>67346 Speyer</p>
            <p>Geschäftsführer: Lukas Bergmann</p>
            <p>USt-IdNr.: DE987654321</p>
            <p>E-Mail: kontakt@alpen-snacks.de</p>
            </body></html>
            """
        else:
            html = """
            <html><head><title>Alpen Snacks Shop</title></head><body>
            <script src="https://cdn.shopify.com/s/files/theme.js"></script>
            <button>In den Warenkorb</button>
            <p>Versand per DHL aus unserem eigenen Lager.</p>
            <a href="https://alpen-snacks.de/impressum">Impressum</a>
            </body></html>
            """
        return FetchResult(
            requested_url=url,
            final_url=url,
            status_code=200,
            content_type="text/html",
            text=html,
            redirect_chain=[],
            duration_ms=12,
        )


def test_30_day_shared_cache_hit_and_free_plan_3_per_24h_quota() -> None:
    pro_tid, pro_uid = _create_tenant(
        name="Pro 3PL",
        email="pro@3pl.de",
        plan_tier="pro",
        daily_limit=50,
    )
    free_tid, free_uid = _create_tenant(
        name="Free 3PL",
        email="free@3pl.de",
        plan_tier="free",
        daily_limit=3,
    )
    serp = StubSerpProvider()

    with SessionLocal() as db:
        cache_svc = OnDemandCacheService(db, serp_provider=serp)

        # 1. Cold-Miss durch Pro-Tenant -> 1 DataForSEO SERP Call
        res1 = asyncio.run(
            cache_svc.discover_niche_shops(
                tenant_id=pro_tid,
                user_id=pro_uid,
                query_text="Kaffee   Onlineshop",
                enqueue_crawler_enrichment=False,
            )
        )
        assert res1.cache_status == "cold_miss_fetched"
        assert res1.quota_consumed is True
        assert len(res1.shops) == 2
        assert len(serp.calls) == 1

        # 2. Free-Tenant sucht dieselbe Nische innerhalb von 30 Tagen -> CACHE HIT!
        # Kein DataForSEO-Call, kein Abzug vom 3/24h-Kontingent!
        res2 = asyncio.run(
            cache_svc.discover_niche_shops(
                tenant_id=free_tid,
                user_id=free_uid,
                query_text="kaffee onlineshop",
                enqueue_crawler_enrichment=False,
            )
        )
        assert res2.cache_status == "hit"
        assert res2.quota_consumed is False
        assert res2.remaining_live_searches_24h == 3
        assert len(serp.calls) == 1

        # 3. Unbegrenzte lokale Cache-Suche im Free-Plan verbraucht 0 Kontingent
        cached_rows, total = cache_svc.search_cached_shops(search="kaffee")
        assert total == 2
        assert len(cached_rows) == 2

        # 4. Upstream-Fehler darf dem Free-Tenant KEINEN seiner 3 Slots abziehen
        failing_svc = OnDemandCacheService(db, serp_provider=StubSerpProvider(fail=True))
        with pytest.raises(DiscoveryProviderError):
            asyncio.run(
                failing_svc.discover_niche_shops(
                    tenant_id=free_tid,
                    user_id=free_uid,
                    query_text="Fehlversuch Onlineshop",
                    enqueue_crawler_enrichment=False,
                )
            )
        rem_after_fail, _, _ = cache_svc.get_remaining_live_searches_24h(free_tid)
        assert rem_after_fail == 3

        # 5. Free-Tenant führt 3 echte Live-Cache-Miss-Suchen aus -> erlaubt
        for idx, niche in enumerate(["Keramik", "Naturkosmetik", "Haustierbedarf"], start=1):
            miss_res = asyncio.run(
                cache_svc.discover_niche_shops(
                    tenant_id=free_tid,
                    user_id=free_uid,
                    query_text=f"{niche} Onlineshop",
                    enqueue_crawler_enrichment=False,
                )
            )
            assert miss_res.quota_consumed is True
            assert miss_res.remaining_live_searches_24h == 3 - idx

        # 6. 4. Live-Cache-Miss-Suche innerhalb von 24h -> hart blockiert (Denial-of-Wallet-Schutz)!
        calls_before = len(serp.calls)
        with pytest.raises(LiveDiscoveryQuotaExceededError) as exc_info:
            asyncio.run(
                cache_svc.discover_niche_shops(
                    tenant_id=free_tid,
                    user_id=free_uid,
                    query_text="rennrad zubehör onlineshop",
                    enqueue_crawler_enrichment=False,
                )
            )
        assert exc_info.value.limit == 3
        assert exc_info.value.used == 3
        assert len(serp.calls) == calls_before

        # 7. Ablauf der 30-Tage-TTL -> erneute Suche durch Pro-Tenant aktualisiert den Cache
        cache_entry = db.execute(
            select(GlobalSearchCache).where(GlobalSearchCache.query_hash == res1.query_hash)
        ).scalar_one()
        cache_entry.expires_at = datetime.now(timezone.utc) - timedelta(minutes=5)
        db.commit()

        res_refreshed = asyncio.run(
            cache_svc.discover_niche_shops(
                tenant_id=pro_tid,
                query_text="Kaffee Onlineshop",
                enqueue_crawler_enrichment=False,
            )
        )
        assert res_refreshed.cache_status == "refreshed"
        assert len(serp.calls) == calls_before + 1


def test_zero_cost_crawler_ttl_and_dsgvo_opt_out_preservation() -> None:
    http_stub = StubSafeHttpClient()

    with SessionLocal() as db:
        cache_svc = OnDemandCacheService(
            db,
            serp_provider=StubSerpProvider(),
            http_client=http_stub,  # type: ignore[arg-type]
        )

        # 1. Cold-Miss auf Einzeldomain crawlt Homepage + Impressum (0 € API-Kosten)
        res1 = asyncio.run(
            cache_svc.lookup_or_fetch_domain(
                "https://www.alpen-snacks.de/?utm_source=ads",
                prefer_async_refresh=False,
            )
        )
        assert res1.cache_status == "cold_miss_fetched"
        assert res1.shop.domain == "alpen-snacks.de"
        assert res1.shop.shop_system == "shopify"
        assert res1.shop.company_name == "Alpen Snacks GmbH"
        assert res1.shop.vat_id == "DE987654321"
        assert res1.shop.traffic_estimate is None  # Kein Traffic-Call bei Suche/Crawl!
        fetches_after_first = len(http_stub.fetched_urls)
        assert fetches_after_first >= 2

        # 2. Zweiter Abruf innerhalb von 30 Tagen -> sofortiger Cache-Hit (0 HTTP-Requests)
        res2 = asyncio.run(
            cache_svc.lookup_or_fetch_domain("alpen-snacks.de", prefer_async_refresh=False)
        )
        assert res2.cache_status == "hit"
        assert len(http_stub.fetched_urls) == fetches_after_first

        # 3. Kontakt legt DSGVO-Widerspruch ein -> Re-Crawl nach >30 Tagen darf Opt-out NICHT überschreiben!
        contacts = (
            db.execute(select(GlobalContact).where(GlobalContact.shop_id == res1.shop.id))
            .scalars()
            .all()
        )
        assert len(contacts) >= 1
        target_contact_id = contacts[0].id
        contacts[0].is_opted_out = True
        res1.shop.crawler_fetched_at = datetime.now(timezone.utc) - timedelta(days=35)
        db.commit()

        res3 = asyncio.run(
            cache_svc.lookup_or_fetch_domain("alpen-snacks.de", prefer_async_refresh=False)
        )
        assert res3.cache_status == "refreshed"
        reloaded_contact = db.get(GlobalContact, target_contact_id)
        assert reloaded_contact is not None
        assert reloaded_contact.is_opted_out is True


def test_tenant_specific_icp_scoring_isolation() -> None:
    http_stub = StubSafeHttpClient()
    with SessionLocal() as db:
        cache_svc = OnDemandCacheService(
            db,
            serp_provider=StubSerpProvider(),
            http_client=http_stub,  # type: ignore[arg-type]
        )
        shop = asyncio.run(
            cache_svc.lookup_or_fetch_domain("alpen-snacks.de", prefer_async_refresh=False)
        ).shop
        shop_id = shop.id

    speyer_tid, _ = _create_tenant(name="Speyer 3PL", email="speyer@3pl.de", plan_tier="pro")
    hamburg_tid, _ = _create_tenant(name="Hamburg 3PL", email="hh@3pl.de", plan_tier="pro")
    free_tid, _ = _create_tenant(name="Free 3PL", email="free-icp@3pl.de", plan_tier="free")

    with SessionLocal() as db:
        scorer = TenantScoringService(db)

        # Free-Plan darf keine individuellen ICP-Gewichte speichern
        with pytest.raises(PlanFeatureForbiddenError):
            scorer.update_tenant_icp_weights(
                tenant_id=free_tid,
                config=IcpProfileConfig(),
            )

        # Speyer 3PL priorisiert PLZ 67xxx + Shopify; Hamburg 3PL priorisiert nur PLZ 20xxx + JTL
        cfg_speyer = IcpProfileConfig(
            regional_postal_prefixes=["67"],
            core_wms_platforms=["shopify"],
        )
        cfg_hamburg = IcpProfileConfig(
            regional_postal_prefixes=["20"],
            core_wms_platforms=["jtl_shop"],
            secondary_platforms=[],
        )
        scorer.update_tenant_icp_weights(tenant_id=speyer_tid, config=cfg_speyer)
        scorer.update_tenant_icp_weights(tenant_id=hamburg_tid, config=cfg_hamburg)

        prof_speyer = scorer.score_shop_for_tenant(tenant_id=speyer_tid, shop_id=shop_id)
        prof_hamburg = scorer.score_shop_for_tenant(tenant_id=hamburg_tid, shop_id=shop_id)

        assert prof_speyer.icp_score is not None
        assert prof_hamburg.icp_score is not None
        assert prof_speyer.icp_score > prof_hamburg.icp_score


def test_atomic_unlock_concurrency_idempotency_dsgvo_and_traffic_enrichment() -> None:
    now = datetime.now(timezone.utc)
    shop_ids: list[uuid.UUID] = []
    with SessionLocal() as db:
        for i in range(6):
            s = GlobalShop(
                domain=f"concurrent-shop-{i}.de",
                is_ecommerce_shop=True,
                shop_system="shopware",
                country_code="DE",
                created_at=now,
                updated_at=now,
            )
            db.add(s)
            db.flush()
            db.add(
                GlobalContact(
                    shop_id=s.id,
                    dedup_key=compute_contact_dedup_key(
                        full_name=f"Gründer {i}",
                        email=f"ceo@concurrent-shop-{i}.de",
                    ),
                    full_name=f"Gründer {i}",
                    role="Geschäftsführer",
                    email=f"ceo@concurrent-shop-{i}.de",
                    is_opted_out=False,
                )
            )
            shop_ids.append(s.id)

        opted_out_shop = GlobalShop(
            domain="widerspruch-shop.de",
            is_ecommerce_shop=True,
            created_at=now,
            updated_at=now,
        )
        db.add(opted_out_shop)
        db.flush()
        db.add(
            GlobalContact(
                shop_id=opted_out_shop.id,
                dedup_key=compute_contact_dedup_key(
                    full_name="Gesperrter Kontakt",
                    email="privacy@widerspruch-shop.de",
                ),
                full_name="Gesperrter Kontakt",
                email="privacy@widerspruch-shop.de",
                is_opted_out=True,
                opted_out_at=now,
            )
        )
        db.commit()
        opted_out_shop_id = opted_out_shop.id

    free_tid, _ = _create_tenant(name="Free", email="free-unlock@3pl.de", plan_tier="free")
    pro_tid, pro_uid = _create_tenant(name="Pro Race", email="race@3pl.de", plan_tier="pro")

    traffic_stub = StubTrafficProvider()

    with SessionLocal() as db:
        credit_svc = CreditLedgerService(db, traffic_provider=traffic_stub)

        # 1. Free-Plan darf keinen Shop freischalten
        with pytest.raises(PlanFeatureForbiddenError):
            asyncio.run(credit_svc.unlock_shop(tenant_id=free_tid, shop_id=shop_ids[0]))

        # 2. Exakt 1 Credit aufladen (inkl. Stripe-Payment-Idempotenzprüfung)
        g1 = credit_svc.grant_credits(
            tenant_id=pro_tid,
            amount=1,
            reason="stripe_topup",
            external_payment_id="pi_race_test_1",
        )
        g2 = credit_svc.grant_credits(
            tenant_id=pro_tid,
            amount=1,
            reason="stripe_topup",
            external_payment_id="pi_race_test_1",
        )
        assert g1.already_processed is False
        assert g2.already_processed is True
        assert credit_svc.get_balance(pro_tid) == 1

        # 3. Shop mit reinem DSGVO-Opt-out darf KEINEN Credit kosten!
        with pytest.raises(ShopUnlockBlockedError):
            asyncio.run(credit_svc.unlock_shop(tenant_id=pro_tid, shop_id=opted_out_shop_id))
        assert credit_svc.get_balance(pro_tid) == 1
        assert len(traffic_stub.calls) == 0

    # 4. Echter Concurrency-Stresstest: 6 parallele Threads versuchen gleichzeitig
    # 6 verschiedene Shops mit nur 1 vorhandenem Credit freizuschalten!
    def _worker_unlock(target_shop_id: uuid.UUID) -> str:
        with SessionLocal() as thread_db:
            svc = CreditLedgerService(thread_db, traffic_provider=traffic_stub)
            try:
                res = asyncio.run(
                    svc.unlock_shop(
                        tenant_id=pro_tid,
                        shop_id=target_shop_id,
                        user_id=pro_uid,
                    )
                )
                return "unlocked" if not res.already_unlocked else "idempotent"
            except InsufficientCreditsError:
                return "insufficient"

    with ThreadPoolExecutor(max_workers=6) as pool:
        outcomes = list(pool.map(_worker_unlock, shop_ids))

    assert outcomes.count("unlocked") == 1
    assert outcomes.count("insufficient") == 5

    with SessionLocal() as db:
        credit_svc = CreditLedgerService(db, traffic_provider=traffic_stub)
        assert credit_svc.get_balance(pro_tid) == 0
        assert len(traffic_stub.calls) == 1

        # Finde den einen freigeschalteten Shop -> Traffic-Estimate wurde beim Unlock befüllt
        unlocked_domain = traffic_stub.calls[0][0]
        unlocked_shop = db.execute(
            select(GlobalShop).where(GlobalShop.domain == unlocked_domain)
        ).scalar_one()
        assert unlocked_shop.traffic_estimate == 25000
        assert unlocked_shop.traffic_fetched_at is not None

        # 5. Erneuter Unlock desselben Shops trotz 0 Credits -> dauerhaft kostenlos & idempotent!
        repeat = asyncio.run(
            credit_svc.unlock_shop(tenant_id=pro_tid, shop_id=unlocked_shop.id)
        )
        assert repeat.already_unlocked is True
        assert repeat.credits_charged == 0
        assert repeat.remaining_credits == 0
        assert len(traffic_stub.calls) == 1
