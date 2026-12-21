import asyncio
from decimal import Decimal

from fastapi.testclient import TestClient
import pytest
from redis.asyncio import from_url as redis_from_url
from sqlalchemy import text

from app.api.deps import get_discovery_provider_registry, get_queue_namespace
from app.core.config import settings
from app.db.session import SessionLocal
from app.discovery import DiscoveryProviderRegistry, DiscoveryResult
from app.discovery.providers import MockDiscoveryProvider
from app.discovery.repository import DiscoveryRepository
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
                VALUES
                    ('dataforseo', 'DataForSEO', 'serp_api'),
                    ('mock', 'Mock Provider', 'other')
                ON CONFLICT (code) DO NOTHING;
                """
            )
        )
        db.commit()


def test_discovery_campaign_preview_launch_cost_protection_and_one_shot_safety() -> None:
    mock_provider = MockDiscoveryProvider(
        code="mock",
        cost_per_request=Decimal("0.008000"),
        cost_currency="EUR",
    )
    mock_provider.set_results_for_query(
        "Naturkosmetik Onlineshop",
        [
            DiscoveryResult(
                url="https://www.bio-pflege-shop.de/",
                title="Bio Pflege Shop",
                provider="mock",
            )
        ],
    )
    mock_provider.set_results_for_query(
        "Tierbedarf Onlineshop",
        [
            DiscoveryResult(
                url="https://www.pfoten-liebe.de/",
                title="Pfoten Liebe",
                provider="mock",
            )
        ],
    )

    registry = DiscoveryProviderRegistry()
    registry.register(mock_provider)

    app = create_app()
    app.dependency_overrides[get_discovery_provider_registry] = lambda: registry
    app.dependency_overrides[get_queue_namespace] = lambda: "fli_test"

    with TestClient(app) as client:
        # 1. Kostenvorschau für DataForSEO (ohne DB-Schreibzugriff / ohne Kosten)
        df_preview = client.post(
            "/api/v1/discovery/campaigns/preview",
            json={
                "provider_code": "dataforseo",
                "categories": ["Naturkosmetik", "Tierbedarf"],
                "regions": [],
                "intents": ["Onlineshop"],
                "depth": 50,
            },
        )
        assert df_preview.status_code == 200
        df_data = df_preview.json()
        assert df_data["total_combinations"] == 2
        assert df_data["queries_to_run"] == 2
        assert df_data["already_run_skipped"] == 0
        assert df_data["estimated_max_results"] == 100
        assert Decimal(df_data["estimated_cost_usd"]) == Decimal("0.0160")

        # 2. Kampagne über Mock-Provider mit 1 Klick starten
        launch_1 = client.post(
            "/api/v1/discovery/campaigns/launch",
            json={
                "provider_code": "mock",
                "categories": ["Naturkosmetik", "Tierbedarf"],
                "regions": [],
                "intents": ["Onlineshop"],
                "depth": 50,
                "auto_enrich": False,
                "skip_already_run": True,
            },
        )
        assert launch_1.status_code == 202
        body_1 = launch_1.json()
        assert body_1["queries_created"] == 2
        assert body_1["queries_enqueued"] == 2
        assert body_1["already_run_skipped"] == 0
        assert len(body_1["job_ids"]) == 2

        # Einmalige Kampagnen-Queries dürfen NICHT vom periodischen Scheduler geclaimt werden
        with SessionLocal() as db:
            claimed = DiscoveryRepository(db).claim_due_queries(limit=10)
            assert claimed == []

        # 3. Eingereihte Discovery-Jobs über Worker abarbeiten
        async def _consume_all_discovery() -> int:
            processed = 0
            redis_client = redis_from_url(settings.redis_url, decode_responses=True)
            try:
                queue = RedisJobQueue(redis_client, namespace="fli_test")
                ctx = JobExecutionContext(
                    session_factory=SessionLocal,
                    provider_registry=registry,
                    queue=queue,
                )
                while True:
                    item = await queue.dequeue(timeout_seconds=1)
                    if item is None:
                        break
                    job, raw_json = item
                    summary = await execute_job(job, ctx)
                    await queue.ack(job, raw_json, result_summary=summary)
                    processed += 1
            finally:
                await redis_client.aclose()
            return processed

        assert asyncio.run(_consume_all_discovery()) == 2

        # 4. Kostenschutz: erneute Vorschau & erneuter Launch überspringen bereits gelaufene Queries
        preview_after = client.post(
            "/api/v1/discovery/campaigns/preview",
            json={
                "provider_code": "mock",
                "categories": ["Naturkosmetik", "Tierbedarf"],
                "regions": [],
                "intents": ["Onlineshop"],
                "depth": 50,
                "skip_already_run": True,
            },
        ).json()
        assert preview_after["queries_to_run"] == 0
        assert preview_after["already_run_skipped"] == 2

        launch_2 = client.post(
            "/api/v1/discovery/campaigns/launch",
            json={
                "provider_code": "mock",
                "categories": ["Naturkosmetik", "Tierbedarf"],
                "regions": [],
                "intents": ["Onlineshop"],
                "depth": 50,
                "skip_already_run": True,
            },
        )
        assert launch_2.status_code == 202
        body_2 = launch_2.json()
        assert body_2["queries_enqueued"] == 0
        assert body_2["already_run_skipped"] == 2
        assert body_2["job_ids"] == []

        # 5. Dashboard liefert beide getrennten Ansichten (Leads & Discovery)
        dash = client.get("/dashboard")
        assert dash.status_code == 200
        assert 'id="view-leads"' in dash.text
        assert 'id="view-discovery"' in dash.text
        assert "/api/v1/saas/admin/campaigns/launch" in dash.text
