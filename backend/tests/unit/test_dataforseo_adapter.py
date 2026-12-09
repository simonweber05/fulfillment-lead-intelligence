import asyncio
from decimal import Decimal
import json

import httpx
import pytest

from app.discovery import (
    DiscoveryProviderError,
    DiscoveryProviderTimeoutError,
    DiscoveryRateLimitError,
    DiscoveryRequest,
    DiscoveryResponseFormatError,
    DiscoveryUpstreamError,
)
from app.discovery.providers import DataForSEOAdapter


def _build_adapter(
    handler,
    *,
    max_retries: int = 2,
    login: str | None = "test_user",
    password: str | None = "test_pass",
) -> DataForSEOAdapter:
    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport)
    return DataForSEOAdapter(
        login=login,
        password=password,
        max_retries=max_retries,
        backoff_base_seconds=0.0,
        client=client,
    )


def test_dataforseo_parses_organic_results_and_cost() -> None:
    captured_payload: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal captured_payload
        assert request.url.path == "/v3/serp/google/organic/live/advanced"
        assert request.headers["Authorization"].startswith("Basic ")
        captured_payload = json.loads(request.content.decode("utf-8"))[0]
        return httpx.Response(
            200,
            json={
                "status_code": 20000,
                "status_message": "Ok.",
                "cost": 0.002,
                "tasks": [
                    {
                        "id": "12091600-0001-0066-0000-abcdef123456",
                        "status_code": 20000,
                        "status_message": "Ok.",
                        "cost": 0.002,
                        "result": [
                            {
                                "items": [
                                    {
                                        "type": "paid",
                                        "url": "https://ad.example.de/",
                                        "title": "Werbeanzeige (ignorieren)",
                                    },
                                    {
                                        "type": "organic",
                                        "rank_group": 1,
                                        "rank_absolute": 2,
                                        "page": 1,
                                        "domain": "www.kerzen-manufaktur.de",
                                        "url": "https://www.kerzen-manufaktur.de/shop",
                                        "title": "Kerzen Manufaktur Online",
                                        "description": "Handgegossene Sojakerzen",
                                        "breadcrumb": "https://www.kerzen-manufaktur.de › shop",
                                    },
                                    {
                                        "type": "organic",
                                        "rank_group": 2,
                                        "rank_absolute": 3,
                                        "url": "https://duftlicht-speyer.de/",
                                        "title": "Duftlicht Speyer",
                                        "description": "Naturkerzen aus der Pfalz",
                                    },
                                ]
                            }
                        ],
                    }
                ],
            },
        )

    adapter = _build_adapter(handler)
    req = DiscoveryRequest(
        query="Sojakerzen Onlineshop Deutschland",
        country_code="DE",
        language_code="de",
        depth=10,
    )
    res = asyncio.run(adapter.search(req))

    assert captured_payload["keyword"] == "Sojakerzen Onlineshop Deutschland"
    assert captured_payload["location_name"] == "Germany"
    assert captured_payload["language_code"] == "de"
    assert captured_payload["depth"] == 10

    assert res.provider == "dataforseo"
    assert res.external_task_id == "12091600-0001-0066-0000-abcdef123456"
    assert res.results_received == 2
    assert res.request_cost == Decimal("0.002000")
    assert res.cost_currency == "USD"
    assert res.results[0].url == "https://www.kerzen-manufaktur.de/shop"
    assert res.results[0].position == 2
    assert res.results[1].url == "https://duftlicht-speyer.de/"
    assert res.results[1].result_page == 1


def test_dataforseo_handles_empty_items() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status_code": 20000,
                "cost": 0.0006,
                "tasks": [
                    {
                        "id": "task-empty-1",
                        "status_code": 20000,
                        "cost": 0.0006,
                        "result": [{"items": None}],
                    }
                ],
            },
        )

    adapter = _build_adapter(handler)
    res = asyncio.run(adapter.search(DiscoveryRequest(query="keine treffer xyz")))

    assert res.results == []
    assert res.results_received == 0
    assert res.request_cost == Decimal("0.000600")


def test_dataforseo_retries_on_503_and_succeeds() -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls < 3:
            return httpx.Response(503, text="Service Unavailable")
        return httpx.Response(
            200,
            json={
                "status_code": 20000,
                "tasks": [{"id": "task-retry-ok", "status_code": 20000, "cost": 0.001, "result": []}],
            },
        )

    adapter = _build_adapter(handler, max_retries=2)
    res = asyncio.run(adapter.search(DiscoveryRequest(query="retry test")))

    assert calls == 3
    assert res.external_task_id == "task-retry-ok"


def test_dataforseo_raises_rate_limit_after_retries() -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(429, headers={"Retry-After": "0"}, text="Too Many Requests")

    adapter = _build_adapter(handler, max_retries=1)
    with pytest.raises(DiscoveryRateLimitError) as exc_info:
        asyncio.run(adapter.search(DiscoveryRequest(query="rate limit test")))

    assert calls == 2
    assert exc_info.value.retryable is True
    assert exc_info.value.retry_after_seconds == 0


def test_dataforseo_raises_timeout_after_retries() -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("timed out")

    adapter = _build_adapter(handler, max_retries=1)
    with pytest.raises(DiscoveryProviderTimeoutError) as exc_info:
        asyncio.run(adapter.search(DiscoveryRequest(query="timeout test")))

    assert calls == 2
    assert exc_info.value.retryable is True


def test_dataforseo_does_not_retry_on_401_unauthorized() -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(401, json={"status_code": 40100, "status_message": "Unauthorized"})

    adapter = _build_adapter(handler, max_retries=2)
    with pytest.raises(DiscoveryProviderError) as exc_info:
        asyncio.run(adapter.search(DiscoveryRequest(query="auth test")))

    assert calls == 1
    assert exc_info.value.retryable is False


def test_dataforseo_raises_format_error_on_malformed_json() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"{not-valid-json")

    adapter = _build_adapter(handler)
    with pytest.raises(DiscoveryResponseFormatError) as exc_info:
        asyncio.run(adapter.search(DiscoveryRequest(query="bad json")))

    assert exc_info.value.retryable is False


def test_dataforseo_raises_upstream_error_on_502() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="Bad Gateway")

    adapter = _build_adapter(handler, max_retries=0)
    with pytest.raises(DiscoveryUpstreamError) as exc_info:
        asyncio.run(adapter.search(DiscoveryRequest(query="502 test")))

    assert exc_info.value.status_code == 502
    assert exc_info.value.retryable is True


def test_dataforseo_requires_credentials() -> None:
    adapter = _build_adapter(lambda _req: httpx.Response(200), login=None, password=None)
    with pytest.raises(DiscoveryProviderError) as exc_info:
        asyncio.run(adapter.search(DiscoveryRequest(query="no creds")))

    assert exc_info.value.retryable is False


def test_dataforseo_resolves_google_goto_urls_nested_containers_and_filters_aggregators() -> None:
    captured_payload: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal captured_payload
        captured_payload = json.loads(request.content.decode("utf-8"))[0]
        return httpx.Response(
            200,
            json={
                "status_code": 20000,
                "cost": 0.002,
                "tasks": [
                    {
                        "id": "task-eu-goto-1",
                        "status_code": 20000,
                        "cost": 0.002,
                        "result": [
                            {
                                "items": [
                                    {
                                        "type": "popular_products",
                                        "items": [
                                            {
                                                "type": "popular_products_element",
                                                "url": "https://google.com/goto?url=CAES...",
                                                "domain": "google.com",
                                            }
                                        ],
                                    },
                                    {
                                        "type": "organic",
                                        "rank_group": 1,
                                        "rank_absolute": 2,
                                        "page": 1,
                                        "domain": "google.com",
                                        "title": "https://shopsphereco.com/collections/tech-gadgets",
                                        "url": "https://google.com/goto?url=CAES123",
                                        "breadcrumb": "https://shopsphereco.com › tech-...",
                                        "website_name": "shopsphereco.com",
                                    },
                                    {
                                        "type": "results_container",
                                        "title": "Geschäfte",
                                        "items": [
                                            {
                                                "type": "organic",
                                                "rank_group": 1,
                                                "rank_absolute": 0,
                                                "page": 1,
                                                "domain": "google.com",
                                                "title": "Buy gadgets on AliExpress",
                                                "url": "https://google.com/goto?url=CAES_ALI",
                                                "breadcrumb": "https://www.aliexpress.com/w/wholesale-gadgets.html",
                                                "website_name": "AliExpress",
                                                "checks": ["is_store"],
                                            },
                                            {
                                                "type": "organic",
                                                "rank_group": 2,
                                                "rank_absolute": 0,
                                                "page": 1,
                                                "domain": "google.com",
                                                "title": "Gadgets, cadeaux — getDigital",
                                                "url": "https://google.com/goto?url=CAES_GD",
                                                "breadcrumb": "https://www.getdigital.fr/",
                                                "website_name": "getDigital",
                                                "checks": ["is_store"],
                                            },
                                        ],
                                    },
                                    {
                                        "type": "organic",
                                        "rank_group": 2,
                                        "rank_absolute": 4,
                                        "page": 1,
                                        "domain": "google.com",
                                        "title": "Gadgets - Prime Essential Goods",
                                        "url": "https://google.com/goto?url=CAES_PRIME",
                                        "breadcrumb": "https://primeessentialsgoods.com › ...",
                                        "website_name": "primeessentialsgoods.com",
                                    },
                                    {
                                        "type": "organic",
                                        "rank_group": 3,
                                        "rank_absolute": 5,
                                        "page": 1,
                                        "domain": "google.com",
                                        "title": "GADGET SHOP ONLINE",
                                        "url": "https://google.com/goto?url=CAES_YT",
                                        "breadcrumb": "https://www.youtube.com › chan...",
                                        "website_name": "YouTube",
                                    },
                                    {
                                        "type": "organic",
                                        "rank_group": 4,
                                        "rank_absolute": 6,
                                        "page": 1,
                                        "domain": "google.com",
                                        "title": "https://gadgetik.com/collections/all?srsltid=AY6E9...",
                                        "url": "https://google.com/goto?url=CAES_GAD",
                                        "breadcrumb": "https://gadgetik.com › collections",
                                        "website_name": "gadgets 4 everyone ltd",
                                    },
                                ]
                            }
                        ],
                    }
                ],
            },
        )

    adapter = _build_adapter(handler)
    res = asyncio.run(adapter.search(DiscoveryRequest(query="Gadget Onlineshop", country_code="DE")))

    assert captured_payload["se_domain"] == "google.de"
    resolved_urls = [item.url for item in res.results]
    assert resolved_urls == [
        "https://shopsphereco.com/collections/tech-gadgets",
        "https://www.getdigital.fr/",
        "https://primeessentialsgoods.com",
        "https://gadgetik.com/collections/all",
    ]
    assert all("google.com" not in u for u in resolved_urls)
    assert all("aliexpress.com" not in u for u in resolved_urls)
    assert all("youtube.com" not in u for u in resolved_urls)


def test_dataforseo_marks_task_status_40101_as_retryable() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status_code": 20000,
                "tasks": [
                    {
                        "id": "task-40101",
                        "status_code": 40101,
                        "status_message": "Internal SE Server Error.",
                        "result": None,
                    }
                ],
            },
        )

    adapter = _build_adapter(handler, max_retries=0)
    with pytest.raises(DiscoveryProviderError) as exc_info:
        asyncio.run(adapter.search(DiscoveryRequest(query="Sport Speyer Onlineshop")))

    assert exc_info.value.retryable is True


def test_dataforseo_accepts_partial_results_status_40106() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status_code": 20000,
                "cost": 0.012,
                "tasks": [
                    {
                        "id": "task-40106",
                        "status_code": 40106,
                        "status_message": "Task completed with partial results.",
                        "cost": 0.012,
                        "result": [
                            {
                                "items": [
                                    {
                                        "type": "organic",
                                        "rank_group": 1,
                                        "rank_absolute": 1,
                                        "page": 1,
                                        "domain": "www.duftkerzen-pfalz.de",
                                        "url": "https://www.duftkerzen-pfalz.de/",
                                        "title": "Duftkerzen Pfalz",
                                    }
                                ]
                            }
                        ],
                    }
                ],
            },
        )

    adapter = _build_adapter(handler, max_retries=0)
    res = asyncio.run(adapter.search(DiscoveryRequest(query="Duftkerzen Onlineshop", depth=100)))

    assert res.results_received == 1
    assert res.results[0].url == "https://www.duftkerzen-pfalz.de/"
    assert res.request_cost == Decimal("0.012000")
    assert res.raw_metadata["partial"] is True
    assert res.raw_metadata["task_status_code"] == 40106
