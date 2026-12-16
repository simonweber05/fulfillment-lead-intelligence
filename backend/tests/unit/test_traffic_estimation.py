import asyncio
from decimal import Decimal
import json

import httpx
import pytest

from app.db.models.saas_models import compute_contact_dedup_key
from app.discovery.base import DiscoveryProviderError
from app.discovery.traffic_estimation import (
    DataForSEOBulkTrafficAdapter,
    NoopTrafficEstimationProvider,
)


def test_contact_dedup_key_is_deterministic_and_case_insensitive() -> None:
    k1 = compute_contact_dedup_key(
        full_name="  Max   Mustermann ",
        email="MAX@Example.de ",
        role="Geschäftsführer",
    )
    k2 = compute_contact_dedup_key(
        full_name="max mustermann",
        email="max@example.de",
        role="CEO",
    )
    k3 = compute_contact_dedup_key(
        full_name="Max Mustermann",
        email=None,
        role="Geschäftsführer",
    )
    assert k1 == k2
    assert k1 != k3


def test_noop_traffic_provider_returns_zero_cost() -> None:
    provider = NoopTrafficEstimationProvider()
    res = asyncio.run(provider.estimate_bulk_traffic(["example.de"]))
    assert provider.provider_code == "noop"
    assert res.estimates_by_domain == {}
    assert res.request_cost_usd == Decimal("0.000000")


def test_dataforseo_bulk_traffic_adapter_parses_etv() -> None:
    captured_payload: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v3/dataforseo_labs/google/bulk_traffic_estimation/live"
        captured_payload.extend(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "status_code": 20000,
                "cost": 0.0103,
                "tasks": [
                    {
                        "id": "task-labs-123",
                        "status_code": 20000,
                        "cost": 0.0103,
                        "result": [
                            {
                                "items": [
                                    {
                                        "target": "example.de",
                                        "metrics": {
                                            "organic": {"etv": 14820.6, "count": 430},
                                            "paid": {"etv": 210.2, "count": 8},
                                        },
                                    }
                                ]
                            }
                        ],
                    }
                ],
            },
        )

    transport = httpx.MockTransport(handler)

    async def _run() -> None:
        async with httpx.AsyncClient(transport=transport) as http_client:
            adapter = DataForSEOBulkTrafficAdapter(
                login="dfs_user",
                password="dfs_password",
                client=http_client,
            )
            assert adapter.is_configured is True
            res = await adapter.estimate_bulk_traffic(
                ["Example.de.", "example.de"],
                country_code="DE",
            )
            assert res.external_task_id == "task-labs-123"
            assert res.request_cost_usd == Decimal("0.010300")
            assert captured_payload[0]["targets"] == ["example.de"]
            est = res.estimates_by_domain["example.de"]
            assert est.monthly_organic_etv == 14821
            assert est.monthly_paid_etv == 210

    asyncio.run(_run())


def test_dataforseo_bulk_traffic_requires_credentials() -> None:
    adapter = DataForSEOBulkTrafficAdapter(login=None, password=None)
    assert adapter.is_configured is False
    with pytest.raises(DiscoveryProviderError):
        asyncio.run(adapter.estimate_bulk_traffic(["example.de"]))
