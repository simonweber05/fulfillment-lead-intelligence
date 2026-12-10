import asyncio
from decimal import Decimal
import uuid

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
                    intelligence.lead_scores,
                    intelligence.extraction_evidences,
                    intelligence.entity_profiles,
                    crawler.fetched_pages,
                    crawler.crawl_runs,
                    registry.domain_exclusions,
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


def test_end_to_end_scoring_pipeline_worker_kpis_filtering_and_exclusions() -> None:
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
            ),
            DiscoveryResult(
                url="https://www.kanzlei-speyer-test.de/",
                title="Kanzlei Speyer",
                provider="mock",
            ),
        ],
    )
    registry = DiscoveryProviderRegistry()
    registry.register(mock_provider)

    def http_handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        path = request.url.path
        if path == "/robots.txt":
            return httpx.Response(404)

        if host == "www.pfalz-kerzen-shop.de":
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
                        <p>19,90 € inkl. MwSt. - In den Warenkorb - Zur Kasse</p>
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
                        "Wormser Landstr. 5, 67346 Speyer, Amtsgericht Ludwigshafen HRB 70111, "
                        "USt-IdNr. DE321654987, Telefon: +49 6232 987654, "
                        "E-Mail: info@pfalz-kerzen-shop.de</body></html>"
                    ),
                )
            if path == "/versand":
                return httpx.Response(
                    200,
                    headers={"Content-Type": "text/html; charset=utf-8"},
                    text=(
                        "<html><body>Versand aus unserem eigenen Lager mit DHL und Hermes. "
                        "Wir versenden über 35 Pakete täglich. Lagermitarbeiter gesucht. "
                        "EU-weiter Versand. Versandkostenfrei ab 45,00 €. "
                        '<a href="/produkt/a">A</a>' * 12
                        + "</body></html>"
                    ),
                )

        if host == "www.kanzlei-speyer-test.de" and path == "/":
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html; charset=utf-8"},
                text=(
                    "<html><head><title>Kanzlei Speyer</title></head>"
                    "<body><h1>Steuerberatung in Speyer</h1>"
                    "<p>Wir beraten den Mittelstand bei Jahresabschlüssen.</p></body></html>"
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
        items = domains_resp.json()["items"]
        domain_by_name = {item["registrable_domain"]: item for item in items}
        shop_domain = domain_by_name["pfalz-kerzen-shop.de"]
        non_shop_domain = domain_by_name["kanzlei-speyer-test.de"]
        shop_entity_id = shop_domain["web_entities"][0]["public_id"]
        non_shop_entity_id = non_shop_domain["web_entities"][0]["public_id"]

        # 2. Fehlerpfade vor Extraktion: 404 für unbekannte Entity, 422 für fehlendes EntityProfile
        unknown_id = uuid.uuid4()
        assert client.post(f"/api/v1/scoring/entities/{unknown_id}/score").status_code == 404
        assert client.get(f"/api/v1/scoring/entities/{unknown_id}/score").status_code == 404
        assert client.post(f"/api/v1/scoring/entities/{shop_entity_id}/score").status_code == 422

        # 3. Crawlen & Extrahieren beider Entities
        for entity_id in (shop_entity_id, non_shop_entity_id):
            assert client.post(f"/api/v1/crawler/entities/{entity_id}/crawl").status_code == 200
            assert (
                client.post(f"/api/v1/extraction/entities/{entity_id}/extract").status_code == 200
            )

        # 4. Shop-Entity asynchron über RedisJobQueue + Worker-Handler bewerten
        enq_resp = client.post(f"/api/v1/scoring/entities/{shop_entity_id}/enqueue")
        assert enq_resp.status_code == 202
        assert enq_resp.json()["created"] is True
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
        assert job_resp.json()["result"]["tier"] == "A"

        # 5. Gespeicherten Score prüfen & idempotentes Re-Scoring testen
        score_resp = client.get(f"/api/v1/scoring/entities/{shop_entity_id}/score")
        assert score_resp.status_code == 200
        score_data = score_resp.json()
        assert score_data["scoring_version"] == "icp_v2"
        assert score_data["tier"] == "A"
        assert score_data["is_qualified_lead"] is True
        assert score_data["lead_type"] == "new_fulfillment"
        assert Decimal(score_data["fit_score"]) >= Decimal("75.00")
        assert Decimal(score_data["intent_score"]) >= Decimal("70.00")
        assert Decimal(score_data["confidence_score"]) >= Decimal("80.00")
        assert Decimal(score_data["total_score"]) >= Decimal("75.00")
        assert len(score_data["score_reasons"]) >= 8

        rescore_resp = client.post(f"/api/v1/scoring/entities/{shop_entity_id}/score")
        assert rescore_resp.status_code == 200
        assert rescore_resp.json()["public_id"] == score_data["public_id"]

        # 6. Discovery-Query KPIs prüfen (total_qualified_leads einmalig erhöht)
        queries_resp = client.get("/api/v1/discovery/queries")
        q_stats = queries_resp.json()[0]
        assert q_stats["total_qualified_leads"] == 1
        assert Decimal(q_stats["kpis"]["cost_per_qualified_lead"]) == Decimal("0.0020")

        # 7. Nicht-Shop synchron bewerten -> disqualified
        non_shop_score = client.post(f"/api/v1/scoring/entities/{non_shop_entity_id}/score")
        assert non_shop_score.status_code == 200
        assert non_shop_score.json()["tier"] == "disqualified"
        assert Decimal(non_shop_score.json()["total_score"]) == Decimal("0.00")
        assert non_shop_score.json()["is_qualified_lead"] is False
        assert "not_ecommerce_shop" in non_shop_score.json()["disqualification_reasons"]

        # 8. Lead-Listing & Filter prüfen (Sortierung total_score DESC)
        all_leads = client.get("/api/v1/scoring/leads")
        assert all_leads.status_code == 200
        assert all_leads.json()["total"] == 2
        assert all_leads.json()["items"][0]["registrable_domain"] == "pfalz-kerzen-shop.de"
        assert all_leads.json()["items"][1]["registrable_domain"] == "kanzlei-speyer-test.de"

        qualified_leads = client.get("/api/v1/scoring/leads?qualified_only=true&tier=A&platform=shopify")
        assert qualified_leads.status_code == 200
        assert qualified_leads.json()["total"] == 1
        assert qualified_leads.json()["items"][0]["detected_platform"] == "shopify"

        empty_platform = client.get("/api/v1/scoring/leads?platform=magento")
        assert empty_platform.status_code == 200
        assert empty_platform.json()["total"] == 0

        # 9. Aktive Sales-Sperre disqualifiziert Lead bei erneutem Scoring
        excl_resp = client.post(
            f"/api/v1/domains/{shop_domain['public_id']}/exclusions",
            json={
                "scope": "sales",
                "reason_code": "existing_customer",
                "reason_text": "Bereits Bestandskunde",
                "created_by": "test_runner",
            },
        )
        assert excl_resp.status_code == 201

        disq_resp = client.post(f"/api/v1/scoring/entities/{shop_entity_id}/score")
        assert disq_resp.status_code == 200
        assert disq_resp.json()["tier"] == "disqualified"
        assert Decimal(disq_resp.json()["total_score"]) == Decimal("0.00")
        assert disq_resp.json()["is_qualified_lead"] is False
        assert "active_domain_exclusion" in disq_resp.json()["disqualification_reasons"]
