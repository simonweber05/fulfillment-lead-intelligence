import asyncio
from decimal import Decimal
import json

import httpx
import pytest

from app.crm.base import CrmConfigurationError, CrmLeadPayload, CrmSyncError
from app.crm.hubspot import HubSpotCrmAdapter


def _sample_payload() -> CrmLeadPayload:
    return CrmLeadPayload(
        registrable_domain="pfalz-kerzen-shop.de",
        canonical_url="https://www.pfalz-kerzen-shop.de/",
        tier="A",
        total_score=Decimal("94.00"),
        legal_name="Pfalz Kerzen Manufaktur UG (haftungsbeschränkt)",
        legal_form="UG (haftungsbeschränkt)",
        detected_platform="shopify",
        postal_code="67346",
        city="Speyer",
        country_code="DE",
        contact_email="info@pfalz-kerzen-shop.de",
        contact_phone="+49 6232 987654",
        decision_maker_name="Max Mustermann",
        decision_maker_role="Geschäftsführer",
        shipping_carriers=["DHL", "Hermes"],
        self_fulfillment_hint=True,
        vat_id="DE321654987",
        top_reasons=["Kern-WMS-Plattform Shopify"],
    )


def test_hubspot_creates_company_when_domain_not_found() -> None:
    calls: list[tuple[str, str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        calls.append((request.method, request.url.path, body))
        assert request.headers["Authorization"] == "Bearer test-token"

        if request.url.path == "/crm/v3/objects/companies/search":
            return httpx.Response(200, json={"total": 0, "results": []})
        if request.url.path == "/crm/v3/objects/companies" and request.method == "POST":
            return httpx.Response(201, json={"id": "hs-company-101"})
        return httpx.Response(404)

    adapter = HubSpotCrmAdapter(
        access_token="test-token",
        ip_resolver=lambda _host: ["104.18.0.1"],
        transport=httpx.MockTransport(handler),
    )

    result = asyncio.run(adapter.upsert_lead(_sample_payload()))
    assert result.external_object_id == "hs-company-101"
    assert result.action == "created"
    assert len(calls) == 2
    created_props = calls[1][2]["properties"]
    assert created_props["domain"] == "pfalz-kerzen-shop.de"
    assert created_props["city"] == "Speyer"
    assert "Max Mustermann (Geschäftsführer)" in created_props["description"]


def test_hubspot_updates_existing_company_on_domain_match() -> None:
    methods: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(f"{request.method} {request.url.path}")
        if request.url.path == "/crm/v3/objects/companies/search":
            return httpx.Response(200, json={"total": 1, "results": [{"id": "hs-existing-77"}]})
        if request.url.path == "/crm/v3/objects/companies/hs-existing-77":
            return httpx.Response(200, json={"id": "hs-existing-77"})
        return httpx.Response(404)

    adapter = HubSpotCrmAdapter(
        access_token="test-token",
        ip_resolver=lambda _host: ["104.18.0.1"],
        transport=httpx.MockTransport(handler),
    )

    result = asyncio.run(adapter.upsert_lead(_sample_payload()))
    assert result.external_object_id == "hs-existing-77"
    assert result.action == "updated"
    assert methods == [
        "POST /crm/v3/objects/companies/search",
        "PATCH /crm/v3/objects/companies/hs-existing-77",
    ]


def test_hubspot_rejects_missing_token_and_internal_ssrf_base_url() -> None:
    missing_token = HubSpotCrmAdapter(
        access_token=None,
        ip_resolver=lambda _host: ["104.18.0.1"],
    )
    with pytest.raises(CrmConfigurationError):
        asyncio.run(missing_token.upsert_lead(_sample_payload()))

    ssrf_adapter = HubSpotCrmAdapter(
        access_token="test-token",
        base_url="http://127.0.0.1:8080",
        ip_resolver=lambda _host: ["127.0.0.1"],
    )
    with pytest.raises(CrmConfigurationError):
        asyncio.run(ssrf_adapter.upsert_lead(_sample_payload()))


def test_hubspot_raises_crm_sync_error_on_upstream_failure() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="Service Unavailable")

    adapter = HubSpotCrmAdapter(
        access_token="test-token",
        ip_resolver=lambda _host: ["104.18.0.1"],
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(CrmSyncError, match="HTTP 503"):
        asyncio.run(adapter.upsert_lead(_sample_payload()))
