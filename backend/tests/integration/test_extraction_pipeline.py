import asyncio
from decimal import Decimal

from fastapi.testclient import TestClient
import httpx
import pytest
from redis.asyncio import from_url as redis_from_url
from sqlalchemy import text

from app.api.deps import (
    get_discovery_provider_registry,
    get_queue_namespace,
    get_safe_http_client,
)
from app.core.config import settings
from app.crawler.safe_client import SafeHttpClient
from app.db.session import SessionLocal
from app.discovery import DiscoveryProviderRegistry, DiscoveryResult
from app.discovery.providers import MockDiscoveryProvider
from app.main import create_app
from app.workers.handlers import JobExecutionContext, execute_job
from app.workers.queue import RedisJobQueue


@pytest.fixture(autouse=True)
def clean_all_schemas() -> None:
    async def _flush_test_ns() -> None:
        client = redis_from_url(settings.redis_url, decode_responses=True)
        try:
            keys = [k async for k in client.scan_iter(match="fli_test:*")]
            if keys:
                await client.delete(*keys)
        finally:
            await client.aclose()

    asyncio.run(_flush_test_ns())

    with SessionLocal() as db:
        db.execute(
            text(
                """
                TRUNCATE TABLE
                    intelligence.extraction_evidences,
                    intelligence.entity_profiles,
                    crawler.fetched_pages,
                    crawler.crawl_runs,
                    registry.domain_discoveries,
                    registry.discovery_runs,
                    registry.discovery_queries,
                    registry.domains
                RESTART IDENTITY CASCADE;
                """
            )
        )
        db.execute(
            text(
                """
                INSERT INTO registry.discovery_providers (code, display_name, provider_type)
                VALUES ('mock', 'Mock Provider', 'other')
                ON CONFLICT (code) DO NOTHING;
                """
            )
        )
        db.commit()


def test_end_to_end_discovery_crawl_and_extraction_with_evidences() -> None:
    mock_provider = MockDiscoveryProvider(
        code="mock",
        cost_per_request=Decimal("0.002000"),
        cost_currency="EUR",
    )
    mock_provider.set_results_for_query(
        "Naturkerzen Speyer Onlineshop",
        [
            DiscoveryResult(
                url="https://www.pfalz-kerzen-shop.de/",
                title="Pfalz Kerzen Shop",
                provider="mock",
            )
        ],
    )
    registry = DiscoveryProviderRegistry()
    registry.register(mock_provider)

    def http_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/robots.txt":
            return httpx.Response(404)
        if path == "/":
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html; charset=utf-8"},
                text="""
                <html>
                  <head>
                    <title>Pfalz Kerzen Shop</title>
                    <script src="https://cdn.shopify.com/s/files/1/theme.js"></script>
                  </head>
                  <body>
                    <h1>Handgegossene Sojakerzen</h1>
                    <p>19,90 € inkl. MwSt. - In den Warenkorb</p>
                    <a href="/impressum">Impressum</a>
                    <a href="/versand">Versand</a>
                  </body>
                </html>
                """,
            )
        if path == "/impressum":
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html; charset=utf-8"},
                text=(
                    "<html><body>Pfalz Kerzen Manufaktur UG (haftungsbeschränkt), "
                    "Geschäftsführer: Max Mustermann, "
                    "Wormser Landstr. 5, 67346 Speyer, Amtsgericht Ludwigshafen HRB 70111, "
                    "USt-IdNr. DE321654987, E-Mail: info@pfalz-kerzen-shop.de</body></html>"
                ),
            )
        if path == "/versand":
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html; charset=utf-8"},
                text=(
                    "<html><body>Versand aus unserem eigenen Lager mit DHL und Hermes. "
                    "Versandkostenfrei ab 45,00 €.</body></html>"
                ),
            )
        return httpx.Response(404)

    safe_client = SafeHttpClient(
        ip_resolver=lambda _host: ["93.184.216.34"],
        transport=httpx.MockTransport(http_handler),
    )

    app = create_app()
    app.dependency_overrides[get_discovery_provider_registry] = lambda: registry
    app.dependency_overrides[get_safe_http_client] = lambda: safe_client
    app.dependency_overrides[get_queue_namespace] = lambda: "fli_test"

    with TestClient(app) as client:
        # 1. Discovery Query anlegen & ausführen
        q_resp = client.post(
            "/api/v1/discovery/queries",
            json={
                "provider_code": "mock",
                "category": "Naturkerzen",
                "region": "Speyer",
                "intent": "Onlineshop",
            },
        )
        assert q_resp.status_code == 201
        query_id = q_resp.json()["query"]["public_id"]

        run_resp = client.post(f"/api/v1/discovery/queries/{query_id}/run")
        assert run_resp.status_code == 200

        domains_resp = client.get("/api/v1/domains")
        entity_id = domains_resp.json()["items"][0]["web_entities"][0]["public_id"]

        # 2. Website crawlen
        crawl_resp = client.post(f"/api/v1/crawler/entities/{entity_id}/crawl")
        assert crawl_resp.status_code == 200
        assert crawl_resp.json()["pages_fetched"] == 3

        # 3. Extraktion asynchron über Queue + Worker ausführen
        enq_resp = client.post(f"/api/v1/extraction/entities/{entity_id}/enqueue")
        assert enq_resp.status_code == 202
        job_id = enq_resp.json()["job"]["job_id"]

        async def _consume_one() -> None:
            redis_client = redis_from_url(settings.redis_url, decode_responses=True)
            try:
                queue = RedisJobQueue(redis_client, namespace="fli_test")
                item = await queue.dequeue(timeout_seconds=1)
                assert item is not None
                job, raw_json = item
                ctx = JobExecutionContext(
                    session_factory=SessionLocal,
                    provider_registry=registry,
                    queue=queue,
                    http_client=safe_client,
                )
                summary = await execute_job(job, ctx)
                await queue.ack(job, raw_json, result_summary=summary)
            finally:
                await redis_client.aclose()

        asyncio.run(_consume_one())

        job_resp = client.get(f"/api/v1/jobs/{job_id}")
        assert job_resp.status_code == 200
        assert job_resp.json()["status"] == "completed"

        # 4. Profil + Evidenzbelege abrufen
        profile_resp = client.get(f"/api/v1/extraction/entities/{entity_id}/profile")
        assert profile_resp.status_code == 200
        profile = profile_resp.json()
        assert profile["is_ecommerce_shop"] is True
        assert profile["detected_platform"] == "shopify"
        assert profile["legal_name"] == "Pfalz Kerzen Manufaktur UG (haftungsbeschränkt)"
        assert profile["legal_form"] == "UG (haftungsbeschränkt)"
        assert profile["vat_id"] == "DE321654987"
        assert profile["city"] == "Speyer"
        assert profile["decision_makers"] == [
            {"name": "Max Mustermann", "role": "Geschäftsführer"}
        ]
        assert any(ev["signal_key"] == "decision_maker" for ev in profile["evidences"])
        assert profile["shipping_carriers"] == ["DHL", "Hermes"]
        assert profile["fulfillment_signals"]["self_fulfillment_hint"] is True
        assert len(profile["evidences"]) >= 6

        # 5. Prüfen, dass total_shops & cost_per_detected_shop in der Discovery-Query aktualisiert wurden
        queries_resp = client.get("/api/v1/discovery/queries")
        q_stats = queries_resp.json()[0]
        assert q_stats["total_shops"] == 1
        assert Decimal(q_stats["kpis"]["cost_per_detected_shop"]) == Decimal("0.0020")