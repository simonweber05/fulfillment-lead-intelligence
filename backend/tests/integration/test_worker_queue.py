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
from app.main import create_app
from app.workers.handlers import JobExecutionContext, RetryableJobError, execute_job
from app.workers.queue import RedisJobQueue


@pytest.fixture
def test_namespace() -> str:
    return "fli_test"


@pytest.fixture(autouse=True)
def cleanup_test_redis_and_db(test_namespace: str) -> None:
    async def _flush_ns() -> None:
        client = redis_from_url(settings.redis_url, decode_responses=True)
        try:
            keys = [k async for k in client.scan_iter(match=f"{test_namespace}:*")]
            if keys:
                await client.delete(*keys)
        finally:
            await client.aclose()

    asyncio.run(_flush_ns())

    with SessionLocal() as db:
        db.execute(
            text(
                """
                TRUNCATE TABLE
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


def test_queue_idempotency_retry_and_dead_letter_flow(test_namespace: str) -> None:
    async def _run() -> None:
        client = redis_from_url(settings.redis_url, decode_responses=True)
        try:
            queue = RedisJobQueue(client, namespace=test_namespace)

            rec1, created1 = await queue.enqueue(
                "discovery.run_query",
                {"query_public_id": "00000000-0000-0000-0000-000000000001", "depth": 5},
                idempotency_key="same-query",
                max_attempts=2,
            )
            rec2, created2 = await queue.enqueue(
                "discovery.run_query",
                {"query_public_id": "00000000-0000-0000-0000-000000000001", "depth": 5},
                idempotency_key="same-query",
                max_attempts=2,
            )
            assert created1 is True
            assert created2 is False
            assert rec1.job_id == rec2.job_id

            dequeued_1 = await queue.dequeue(timeout_seconds=1)
            assert dequeued_1 is not None
            job_1, raw_1 = dequeued_1
            assert job_1.attempt == 1

            status_1 = await queue.nack(
                job_1,
                raw_1,
                error="temporary timeout",
                retryable=True,
                retry_delay_seconds=0,
            )
            assert status_1 == "retrying"

            promoted = await queue.promote_due_delayed()
            assert promoted == 1

            dequeued_2 = await queue.dequeue(timeout_seconds=1)
            assert dequeued_2 is not None
            job_2, raw_2 = dequeued_2
            assert job_2.attempt == 2

            status_2 = await queue.nack(
                job_2,
                raw_2,
                error="second timeout",
                retryable=True,
                retry_delay_seconds=0,
            )
            assert status_2 == "dead_letter"

            metrics = await queue.queue_metrics()
            assert metrics["pending"] == 0
            assert metrics["processing"] == 0
            assert metrics["dead_letter"] == 1
        finally:
            await client.aclose()

    asyncio.run(_run())


def test_api_enqueue_and_worker_handler_executes_discovery_job(test_namespace: str) -> None:
    mock_provider = MockDiscoveryProvider(
        code="mock",
        cost_per_request=Decimal("0.001500"),
        cost_currency="EUR",
    )
    mock_provider.set_results_for_query(
        "Kaffee Speyer Onlineshop",
        [
            DiscoveryResult(
                url="https://www.roesterei-speyer.de/shop",
                title="Rösterei Speyer",
                provider="mock",
            )
        ],
    )

    registry = DiscoveryProviderRegistry()
    registry.register(mock_provider)

    app = create_app()
    app.dependency_overrides[get_discovery_provider_registry] = lambda: registry
    app.dependency_overrides[get_queue_namespace] = lambda: test_namespace

    with TestClient(app) as client:
        q_resp = client.post(
            "/api/v1/discovery/queries",
            json={
                "provider_code": "mock",
                "category": "Kaffee",
                "region": "Speyer",
                "intent": "Onlineshop",
            },
        )
        assert q_resp.status_code == 201
        query_id = q_resp.json()["query"]["public_id"]

        enq_resp = client.post(
            f"/api/v1/discovery/queries/{query_id}/enqueue",
            json={"depth": 10},
        )
        assert enq_resp.status_code == 202
        enq_body = enq_resp.json()
        assert enq_body["created"] is True
        job_id = enq_body["job"]["job_id"]

        async def _consume_one() -> None:
            redis_client = redis_from_url(settings.redis_url, decode_responses=True)
            try:
                queue = RedisJobQueue(redis_client, namespace=test_namespace)
                item = await queue.dequeue(timeout_seconds=1)
                assert item is not None
                job, raw_json = item
                ctx = JobExecutionContext(
                    session_factory=SessionLocal,
                    provider_registry=registry,
                    queue=queue,
                )
                try:
                    summary = await execute_job(job, ctx)
                except RetryableJobError as exc:
                    await queue.nack(job, raw_json, error=str(exc), retryable=True)
                else:
                    await queue.ack(job, raw_json, result_summary=summary)
            finally:
                await redis_client.aclose()

        asyncio.run(_consume_one())

        job_status_resp = client.get(f"/api/v1/jobs/{job_id}")
        assert job_status_resp.status_code == 200, job_status_resp.text
        assert job_status_resp.json()["status"] == "completed"

        domains_resp = client.get("/api/v1/domains")
        assert domains_resp.status_code == 200
        assert domains_resp.json()["total"] == 1
        assert domains_resp.json()["items"][0]["registrable_domain"] == "roesterei-speyer.de"