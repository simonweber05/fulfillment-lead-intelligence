import asyncio
import csv
from decimal import Decimal
import io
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
                VALUES
                    ('manual', 'Manual Ingest', 'manual'),
                    ('mock', 'Mock Provider', 'other')
                ON CONFLICT (code) DO NOTHING;
                """
            )
        )
        db.commit()


def _make_mock_http_client(
    *,
    requested_hosts: list[str] | None = None,
) -> SafeHttpClient:
    def http_handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        path = request.url.path
        if requested_hosts is not None:
            requested_hosts.append(host)

        if host == "www.robots-blocked-shop.de":
            if path == "/robots.txt":
                return httpx.Response(
                    200,
                    headers={"Content-Type": "text/plain"},
                    text="User-agent: *\nDisallow: /\n",
                )
            return httpx.Response(200, text="<html><body>Blocked</body></html>")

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

    return SafeHttpClient(
        ip_resolver=lambda _host: ["93.184.216.34"],
        transport=httpx.MockTransport(http_handler),
    )


def test_sync_enrich_entity_runs_crawl_extract_score_and_handles_robots_and_exclusions() -> None:
    requested_hosts: list[str] = []
    safe_client = _make_mock_http_client(requested_hosts=requested_hosts)

    app = create_app()
    app.dependency_overrides[get_safe_http_client] = lambda: safe_client

    with TestClient(app) as client:
        # 1. Unbekannte Entity -> 404
        assert client.post(f"/api/v1/pipeline/entities/{uuid.uuid4()}/enrich").status_code == 404

        # 2. Vollständiger Durchlauf für Shop -> Tier A
        reg_shop = client.post(
            "/api/v1/domains",
            json={"url": "https://www.pfalz-kerzen-shop.de/"},
        )
        assert reg_shop.status_code == 201
        shop_entity_id = reg_shop.json()["web_entity"]["public_id"]

        enrich_resp = client.post(f"/api/v1/pipeline/entities/{shop_entity_id}/enrich")
        assert enrich_resp.status_code == 200
        data = enrich_resp.json()
        assert data["status"] == "completed"
        assert data["crawl_status"] == "completed"
        assert data["pages_fetched"] == 3
        assert data["is_ecommerce_shop"] is True
        assert data["detected_platform"] == "shopify"
        assert data["tier"] == "A"
        assert data["is_qualified_lead"] is True
        assert Decimal(data["total_score"]) >= Decimal("75.00")

        # 3. robots.txt verbietet Crawl -> geordneter Abbruch ohne Fehler
        reg_blocked = client.post(
            "/api/v1/domains",
            json={"url": "https://www.robots-blocked-shop.de/"},
        )
        blocked_entity_id = reg_blocked.json()["web_entity"]["public_id"]

        blocked_resp = client.post(f"/api/v1/pipeline/entities/{blocked_entity_id}/enrich")
        assert blocked_resp.status_code == 200
        blocked_data = blocked_resp.json()
        assert blocked_data["status"] == "blocked_robots"
        assert blocked_data["crawl_status"] == "blocked_robots"
        assert blocked_data["pages_fetched"] == 0
        assert blocked_data["total_score"] is None

        # 4. Gesperrte Domain (scope="analysis") -> skipped_excluded ohne HTTP-Abruf
        reg_excl = client.post(
            "/api/v1/domains",
            json={"url": "https://www.excluded-shop.de/"},
        )
        excl_domain_id = reg_excl.json()["domain"]["public_id"]
        excl_entity_id = reg_excl.json()["web_entity"]["public_id"]

        excl_create = client.post(
            f"/api/v1/domains/{excl_domain_id}/exclusions",
            json={"scope": "analysis", "reason_code": "opt_out", "created_by": "test"},
        )
        assert excl_create.status_code == 201

        requested_hosts.clear()
        skipped_resp = client.post(f"/api/v1/pipeline/entities/{excl_entity_id}/enrich")
        assert skipped_resp.status_code == 200
        skipped_data = skipped_resp.json()
        assert skipped_data["status"] == "skipped_excluded"
        assert skipped_data["pages_fetched"] == 0
        assert requested_hosts == []


def test_batch_enqueue_unanalyzed_skips_excluded_domains_and_is_idempotent() -> None:
    app = create_app()
    app.dependency_overrides[get_queue_namespace] = lambda: "fli_test"

    with TestClient(app) as client:
        d1 = client.post("/api/v1/domains", json={"url": "https://www.valid-shop-a.de/"}).json()
        d2 = client.post("/api/v1/domains", json={"url": "https://www.excluded-analysis.de/"}).json()
        d3 = client.post("/api/v1/domains", json={"url": "https://www.excluded-all.de/"}).json()

        assert (
            client.post(
                f"/api/v1/domains/{d2['domain']['public_id']}/exclusions",
                json={"scope": "analysis", "reason_code": "no_crawl", "created_by": "test"},
            ).status_code
            == 201
        )
        assert (
            client.post(
                f"/api/v1/domains/{d3['domain']['public_id']}/exclusions",
                json={"scope": "all", "reason_code": "competitor", "created_by": "test"},
            ).status_code
            == 201
        )

        batch_1 = client.post(
            "/api/v1/pipeline/batch/enqueue-unanalyzed?limit=25&max_subpages=3"
        )
        assert batch_1.status_code == 202
        body_1 = batch_1.json()
        assert body_1["enqueued_count"] == 1
        assert body_1["already_queued_count"] == 0
        assert len(body_1["job_ids"]) == 1

        # Verify queued job targets only the non-excluded entity
        job_detail = client.get(f"/api/v1/jobs/{body_1['job_ids'][0]}").json()
        assert job_detail["job_type"] == "pipeline.enrich_entity"
        assert job_detail["payload"]["web_entity_public_id"] == d1["web_entity"]["public_id"]

        # Zweiter Aufruf ist idempotent (bereits in Queue)
        batch_2 = client.post(
            "/api/v1/pipeline/batch/enqueue-unanalyzed?limit=25&max_subpages=3"
        )
        assert batch_2.status_code == 202
        body_2 = batch_2.json()
        assert body_2["enqueued_count"] == 0
        assert body_2["already_queued_count"] == 1
        assert body_2["job_ids"] == []


def test_discovery_auto_enrich_worker_chain_and_csv_export() -> None:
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
    safe_client = _make_mock_http_client()

    app = create_app()
    app.dependency_overrides[get_discovery_provider_registry] = lambda: registry
    app.dependency_overrides[get_safe_http_client] = lambda: safe_client
    app.dependency_overrides[get_queue_namespace] = lambda: "fli_test"

    with TestClient(app) as client:
        # 1. Discovery Query anlegen & mit auto_enrich=True einreihen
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

        enq_resp = client.post(
            f"/api/v1/discovery/queries/{query_id}/enqueue",
            json={"depth": 10, "auto_enrich": True},
        )
        assert enq_resp.status_code == 202
        discovery_job_id = enq_resp.json()["job"]["job_id"]

        # 2. Alle Jobs in der Queue abarbeiten (1x discovery.run_query + 2x pipeline.enrich_entity)
        async def _drain_queue() -> list[str]:
            processed_types: list[str] = []
            redis_client = redis_from_url(settings.redis_url, decode_responses=True)
            try:
                queue = RedisJobQueue(redis_client, namespace="fli_test")
                ctx = JobExecutionContext(
                    session_factory=SessionLocal,
                    provider_registry=registry,
                    queue=queue,
                    http_client=safe_client,
                )
                while True:
                    item = await queue.dequeue(timeout_seconds=1)
                    if item is None:
                        break
                    job, raw_json = item
                    summary = await execute_job(job, ctx)
                    await queue.ack(job, raw_json, result_summary=summary)
                    processed_types.append(job.job_type)
            finally:
                await redis_client.aclose()
            return processed_types

        processed = asyncio.run(_drain_queue())
        assert processed[0] == "discovery.run_query"
        assert processed.count("pipeline.enrich_entity") == 2

        disc_job = client.get(f"/api/v1/jobs/{discovery_job_id}").json()
        assert disc_job["status"] == "completed"
        assert disc_job["result"]["enqueued_enrich_jobs"] == 2

        # 3. Qualifizierte Leads über CSV-Export herunterladen (Standard: qualified_only=True)
        export_resp = client.get("/api/v1/scoring/leads/export")
        assert export_resp.status_code == 200
        assert export_resp.headers["content-type"].startswith("text/csv")
        assert 'filename="qualified_leads.csv"' in export_resp.headers["content-disposition"]

        rows = list(csv.DictReader(io.StringIO(export_resp.text), delimiter=","))
        assert len(rows) == 1
        lead = rows[0]
        assert lead["tier"] == "A"
        assert Decimal(lead["total_score"]) >= Decimal("75.00")
        assert lead["registrable_domain"] == "pfalz-kerzen-shop.de"
        assert lead["detected_platform"] == "shopify"
        assert lead["postal_code"] == "67346"
        assert lead["city"] == "Speyer"
        assert lead["contact_email"] == "info@pfalz-kerzen-shop.de"
        assert lead["contact_phone"] == "+49 6232 987654"
        assert lead["shipping_carriers"] == "DHL|Hermes"
        assert lead["self_fulfillment_hint"] == "true"
        assert lead["vat_id"] == "DE321654987"
        assert len(lead["top_reasons"].split("|")) == 3

        # 4. Semikolon-Export inkl. nicht-qualifizierter Leads prüfen
        export_all_semi = client.get(
            "/api/v1/scoring/leads/export?qualified_only=false&delimiter=%3B"
        )
        assert export_all_semi.status_code == 200
        all_rows = list(csv.DictReader(io.StringIO(export_all_semi.text), delimiter=";"))
        assert len(all_rows) == 2
        assert all_rows[0]["registrable_domain"] == "pfalz-kerzen-shop.de"
        assert all_rows[1]["tier"] == "disqualified"
