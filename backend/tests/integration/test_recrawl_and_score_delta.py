import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from fastapi.testclient import TestClient
import httpx
import pytest
from redis.asyncio import from_url as redis_from_url
from sqlalchemy import text

from app.api.deps import get_queue_namespace, get_safe_http_client
from app.core.config import settings
from app.crawler.safe_client import SafeHttpClient
from app.db.session import SessionLocal
from app.discovery import DiscoveryProviderRegistry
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
                    intelligence.crm_sync_records,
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
                VALUES ('manual', 'Manual Ingest', 'manual')
                ON CONFLICT (code) DO NOTHING;
                """
            )
        )
        db.commit()


def test_recrawl_stale_entities_tracks_score_delta_and_tier_a_promotion() -> None:
    site_phase = {"upgraded": False}

    def http_handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        path = request.url.path
        if path == "/robots.txt":
            return httpx.Response(404)

        if host == "www.wachsender-shop.de":
            if not site_phase["upgraded"]:
                if path == "/":
                    return httpx.Response(
                        200,
                        headers={"Content-Type": "text/html; charset=utf-8"},
                        text="""
                        <html>
                          <head>
                            <title>Wachsender Shop</title>
                            <script src="https://cdn.shopify.com/s/files/1/theme.js"></script>
                          </head>
                          <body>
                            <p>19,90 € inkl. MwSt. In den Warenkorb</p>
                          </body>
                        </html>
                        """,
                    )
            else:
                if path == "/":
                    return httpx.Response(
                        200,
                        headers={"Content-Type": "text/html; charset=utf-8"},
                        text="""
                        <html>
                          <head>
                            <title>Wachsender Shop</title>
                            <script src="https://cdn.shopify.com/s/files/1/theme.js"></script>
                          </head>
                          <body>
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
                            "<html><body>Wachsender Shop GmbH, Geschäftsführer: Lisa Weber, "
                            "67346 Speyer, Amtsgericht Ludwigshafen HRB 71234, "
                            "USt-IdNr. DE333444555, Telefon: +49 6232 555666, "
                            "E-Mail: hallo@wachsender-shop.de</body></html>"
                        ),
                    )
                if path == "/versand":
                    return httpx.Response(
                        200,
                        headers={"Content-Type": "text/html; charset=utf-8"},
                        text=(
                            "<html><body>Versand aus unserem eigenen Lager per DHL, DPD und Hermes. "
                            "Wir versenden über 40 Pakete täglich. Lagermitarbeiter gesucht. "
                            "EU-weiter Versand. Versandkostenfrei ab 49,00 €. "
                            '<a href="/produkt/a">A</a>' * 12
                            + "</body></html>"
                        ),
                    )

        if host == "www.frischer-shop.de" and path == "/":
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html; charset=utf-8"},
                text=(
                    '<html><head><script src="https://cdn.shopify.com/s/files/1/a.js"></script>'
                    "</head><body><p>14,90 € In den Warenkorb</p></body></html>"
                ),
            )

        return httpx.Response(404)

    safe_client = SafeHttpClient(
        ip_resolver=lambda _host: ["93.184.216.34"],
        transport=httpx.MockTransport(http_handler),
    )

    app = create_app()
    app.dependency_overrides[get_safe_http_client] = lambda: safe_client
    app.dependency_overrides[get_queue_namespace] = lambda: "fli_test"

    with TestClient(app) as client:
        # 1. Zwei Shops registrieren & initial anreichern
        stale_shop = client.post(
            "/api/v1/domains",
            json={"url": "https://www.wachsender-shop.de/"},
        ).json()
        fresh_shop = client.post(
            "/api/v1/domains",
            json={"url": "https://www.frischer-shop.de/"},
        ).json()

        stale_entity_id = stale_shop["web_entity"]["public_id"]
        fresh_entity_id = fresh_shop["web_entity"]["public_id"]

        initial = client.post(f"/api/v1/pipeline/entities/{stale_entity_id}/enrich").json()
        assert initial["status"] == "completed"
        assert initial["tier"] in ("B", "C", "D")
        assert initial["previous_score"] is None
        assert initial["score_delta"] is None
        assert initial["promoted_to_tier_a"] is False
        initial_score = Decimal(initial["total_score"])

        assert (
            client.post(f"/api/v1/pipeline/entities/{fresh_entity_id}/enrich").status_code == 200
        )

        # 2. Nur den ersten Shop künstlich altern lassen (10 Tage alt)
        ten_days_ago = datetime.now(timezone.utc) - timedelta(days=10)
        with SessionLocal() as db:
            db.execute(
                text(
                    """
                    UPDATE intelligence.entity_profiles ep
                    SET extracted_at = :ts
                    FROM registry.web_entities we
                    WHERE we.id = ep.web_entity_id AND we.public_id = :pub_id
                    """
                ),
                {"ts": ten_days_ago, "pub_id": stale_entity_id},
            )
            db.execute(
                text(
                    """
                    UPDATE intelligence.lead_scores ls
                    SET scored_at = :ts
                    FROM registry.web_entities we
                    WHERE we.id = ls.web_entity_id AND we.public_id = :pub_id
                    """
                ),
                {"ts": ten_days_ago, "pub_id": stale_entity_id},
            )
            db.commit()

        # 3. Stale-Batch einreihen -> nur der gealterte Shop wird eingereiht (idempotent)
        batch_1 = client.post(
            "/api/v1/pipeline/batch/enqueue-stale?older_than_hours=168&limit=25"
        )
        assert batch_1.status_code == 202
        assert batch_1.json()["enqueued_count"] == 1
        assert batch_1.json()["already_queued_count"] == 0

        batch_2 = client.post(
            "/api/v1/pipeline/batch/enqueue-stale?older_than_hours=168&limit=25"
        )
        assert batch_2.status_code == 202
        assert batch_2.json()["enqueued_count"] == 0
        assert batch_2.json()["already_queued_count"] == 1

        # 4. Website-Signale verbessern und Re-Crawl-Job über Worker abarbeiten
        site_phase["upgraded"] = True

        async def _consume_one() -> None:
            redis_client = redis_from_url(settings.redis_url, decode_responses=True)
            try:
                queue = RedisJobQueue(redis_client, namespace="fli_test")
                item = await queue.dequeue(timeout_seconds=1)
                assert item is not None
                job, raw_json = item
                ctx = JobExecutionContext(
                    session_factory=SessionLocal,
                    provider_registry=DiscoveryProviderRegistry(),
                    queue=queue,
                    http_client=safe_client,
                )
                summary = await execute_job(job, ctx)
                await queue.ack(job, raw_json, result_summary=summary)
            finally:
                await redis_client.aclose()

        asyncio.run(_consume_one())

        # 5. Score-Delta & Tier-A-Aufstieg prüfen
        updated_score = client.get(f"/api/v1/scoring/entities/{stale_entity_id}/score").json()
        new_total = Decimal(updated_score["total_score"])
        assert updated_score["tier"] == "A"
        assert updated_score["previous_tier"] == initial["tier"]
        assert Decimal(updated_score["previous_score"]) == initial_score
        assert Decimal(updated_score["score_delta"]) == new_total - initial_score
        assert Decimal(updated_score["score_delta"]) > Decimal("0.00")
        assert updated_score["promoted_to_tier_a"] is True

        # 6. Filter promoted_to_tier_a_only prüfen
        promoted_list = client.get("/api/v1/scoring/leads?promoted_to_tier_a_only=true").json()
        assert promoted_list["total"] == 1
        assert promoted_list["items"][0]["registrable_domain"] == "wachsender-shop.de"
        assert promoted_list["items"][0]["promoted_to_tier_a"] is True

        # 7. Erneutes Scoring ohne Veränderung -> Delta 0.00, promoted_to_tier_a=False
        repeat = client.post(f"/api/v1/scoring/entities/{stale_entity_id}/score").json()
        assert repeat["tier"] == "A"
        assert repeat["previous_tier"] == "A"
        assert Decimal(repeat["score_delta"]) == Decimal("0.00")
        assert repeat["promoted_to_tier_a"] is False
