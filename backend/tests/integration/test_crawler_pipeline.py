import asyncio

from fastapi.testclient import TestClient
import httpx
import pytest
from redis.asyncio import from_url as redis_from_url
from sqlalchemy import text

from app.api.deps import get_queue_namespace, get_safe_http_client
from app.core.config import settings
from app.crawler.safe_client import SafeHttpClient
from app.db.session import SessionLocal
from app.discovery.registry import DiscoveryProviderRegistry
from app.main import create_app
from app.workers.handlers import JobExecutionContext, execute_job
from app.workers.queue import RedisJobQueue


@pytest.fixture(autouse=True)
def clean_crawler_and_registry() -> None:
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
                    crawler.fetched_pages,
                    crawler.crawl_runs,
                    registry.domains
                RESTART IDENTITY CASCADE;
                """
            )
        )
        db.commit()


def _build_mock_safe_client(handler) -> SafeHttpClient:
    return SafeHttpClient(
        ip_resolver=lambda _host: ["93.184.216.34"],
        transport=httpx.MockTransport(handler),
    )


def test_crawl_web_entity_fetches_homepage_and_legal_subpages() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/robots.txt":
            return httpx.Response(404, text="Not Found")
        if path == "/":
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html; charset=utf-8"},
                text="""
                <html>
                  <head><title>Speyer Teehaus GmbH</title></head>
                  <body>
                    <h1>Bio Tee Onlineshop</h1>
                    <a href="/impressum">Impressum</a>
                    <a href="/versand">Versandkosten</a>
                  </body>
                </html>
                """,
            )
        if path == "/impressum":
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html; charset=utf-8"},
                text="<html><head><title>Impressum</title></head><body>Speyer Teehaus GmbH, Maximilianstr. 12, 67346 Speyer</body></html>",
            )
        if path == "/versand":
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html; charset=utf-8"},
                text="<html><head><title>Versand</title></head><body>Versand per DHL Paket innerhalb Deutschlands</body></html>",
            )
        return httpx.Response(404, text="Not found")

    safe_client = _build_mock_safe_client(handler)
    app = create_app()
    app.dependency_overrides[get_safe_http_client] = lambda: safe_client

    with TestClient(app) as client:
        reg_resp = client.post(
            "/api/v1/domains",
            json={"url": "https://www.speyer-teehaus.de/"},
        )
        assert reg_resp.status_code == 201
        domain_id = reg_resp.json()["domain"]["public_id"]
        entity_id = reg_resp.json()["web_entity"]["public_id"]

        crawl_resp = client.post(
            f"/api/v1/crawler/entities/{entity_id}/crawl",
            json={"max_subpages": 3},
        )
        assert crawl_resp.status_code == 200
        body = crawl_resp.json()
        assert body["status"] == "completed"
        assert body["robots_allowed"] is True
        assert body["pages_fetched"] == 3
        categories = [p["page_category"] for p in body["pages"]]
        assert categories == ["homepage", "imprint", "shipping"]

        # Prüfen, dass registry.domains auf is_reachable=true und active gesetzt wurde
        with SessionLocal() as db:
            row = db.execute(
                text(
                    "SELECT is_reachable, lifecycle_status "
                    "FROM registry.domains WHERE public_id = :pid"
                ),
                {"pid": domain_id},
            ).one()
            assert row.is_reachable is True
            assert row.lifecycle_status == "active"


def test_crawl_respects_robots_disallow_all() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(
                200,
                headers={"Content-Type": "text/plain"},
                text="User-agent: *\nDisallow: /\n",
            )
        return httpx.Response(200, text="<html>Should not be fetched</html>")

    safe_client = _build_mock_safe_client(handler)
    app = create_app()
    app.dependency_overrides[get_safe_http_client] = lambda: safe_client

    with TestClient(app) as client:
        reg_resp = client.post(
            "/api/v1/domains",
            json={"url": "https://www.gesperrt-shop.de/"},
        )
        entity_id = reg_resp.json()["web_entity"]["public_id"]

        crawl_resp = client.post(f"/api/v1/crawler/entities/{entity_id}/crawl")
        assert crawl_resp.status_code == 200
        body = crawl_resp.json()
        assert body["status"] == "blocked_robots"
        assert body["robots_allowed"] is False
        assert body["pages_fetched"] == 0


def test_enqueue_and_worker_executes_crawler_job() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html"},
            text="<html><head><title>Async Shop</title></head><body>Hallo Welt</body></html>",
        )

    safe_client = _build_mock_safe_client(handler)
    app = create_app()
    app.dependency_overrides[get_safe_http_client] = lambda: safe_client
    app.dependency_overrides[get_queue_namespace] = lambda: "fli_test"

    with TestClient(app) as client:
        reg_resp = client.post(
            "/api/v1/domains",
            json={"url": "https://www.async-crawler-shop.de/"},
        )
        entity_id = reg_resp.json()["web_entity"]["public_id"]

        enq_resp = client.post(
            f"/api/v1/crawler/entities/{entity_id}/enqueue",
            json={"max_subpages": 1},
        )
        assert enq_resp.status_code == 202
        job_id = enq_resp.json()["job"]["job_id"]

        async def _run_worker_once() -> None:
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

        asyncio.run(_run_worker_once())

        status_resp = client.get(f"/api/v1/jobs/{job_id}")
        assert status_resp.status_code == 200
        assert status_resp.json()["status"] == "completed"
        assert status_resp.json()["result"]["pages_fetched"] == 1