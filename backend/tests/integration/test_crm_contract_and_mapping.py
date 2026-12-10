import json

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import text

from app.api.deps import get_crm_connector_registry, get_safe_http_client
from app.crawler.safe_client import SafeHttpClient
from app.crm.hubspot import HubSpotCrmAdapter
from app.crm.registry import CrmConnectorRegistry
from app.db.session import SessionLocal
from app.main import create_app


@pytest.fixture(autouse=True)
def clean_crm_contract_tables() -> None:
    with SessionLocal() as db:
        db.execute(
            text(
                """
                TRUNCATE TABLE
                    intelligence.crm_field_mappings,
                    intelligence.crm_sync_records,
                    intelligence.lead_scores,
                    intelligence.extraction_evidences,
                    intelligence.entity_profiles,
                    crawler.fetched_pages,
                    crawler.crawl_runs,
                    registry.domains
                RESTART IDENTITY CASCADE;
                """
            )
        )
        db.commit()


def test_canonical_lead_contract_field_mapping_protected_guard_and_retry() -> None:
    def website_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/":
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html; charset=utf-8"},
                text=(
                    '<html><head><script src="https://cdn.shopify.com/s/files/1/a.js"></script></head>'
                    "<body><h1>Speyer Tee Shop</h1><p>19,90 € inkl. MwSt. In den Warenkorb</p>"
                    '<a href="/impressum">Impressum</a><a href="/versand">Versand</a></body></html>'
                ),
            )
        if request.url.path == "/impressum":
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html; charset=utf-8"},
                text=(
                    "<html><body>Speyer Tee GmbH, Geschäftsführer: Max Weber, "
                    "67346 Speyer, HRB 99111, USt-IdNr. DE123987456, "
                    "Telefon: +49 6232 112233, E-Mail: kontakt@speyer-tee.de</body></html>"
                ),
            )
        if request.url.path == "/versand":
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html; charset=utf-8"},
                text=(
                    "<html><body>Versand aus unserem eigenen Lager mit DHL und DPD. "
                    "Zeige 1-24 von 140 Produkten. Über 1200 Bestellungen pro Monat. "
                    "Lagermitarbeiter gesucht. Versandkostenfrei ab 40,00 €.</body></html>"
                ),
            )
        return httpx.Response(404)

    hubspot_state = {"fail_next": True, "last_props": {}}

    def hubspot_handler(request: httpx.Request) -> httpx.Response:
        if hubspot_state["fail_next"]:
            return httpx.Response(503, text="Temporary HubSpot outage")

        body = json.loads(request.content.decode("utf-8"))
        if request.url.path == "/crm/v3/objects/companies/search":
            return httpx.Response(200, json={"total": 0, "results": []})
        if request.url.path == "/crm/v3/objects/companies" and request.method == "POST":
            hubspot_state["last_props"] = body["properties"]
            return httpx.Response(201, json={"id": "hs-9001"})
        return httpx.Response(404)

    crm_registry = CrmConnectorRegistry()
    crm_registry.register(
        HubSpotCrmAdapter(
            access_token="test-token-1234",
            ip_resolver=lambda _host: ["104.18.0.1"],
            transport=httpx.MockTransport(hubspot_handler),
        )
    )
    safe_client = SafeHttpClient(
        ip_resolver=lambda _host: ["93.184.216.34"],
        transport=httpx.MockTransport(website_handler),
    )

    app = create_app()
    app.dependency_overrides[get_safe_http_client] = lambda: safe_client
    app.dependency_overrides[get_crm_connector_registry] = lambda: crm_registry

    with TestClient(app) as client:
        reg = client.post("/api/v1/domains", json={"url": "https://www.speyer-tee.de/"}).json()
        entity_id = reg["web_entity"]["public_id"]

        enrich = client.post(f"/api/v1/pipeline/entities/{entity_id}/enrich")
        assert enrich.status_code == 200

        # 1. CRM-agnostischer Datenvertrag prüfen
        contract_resp = client.get(f"/api/v1/crm/leads/{entity_id}/contract")
        assert contract_resp.status_code == 200
        contract = contract_resp.json()
        assert contract["schema_version"] == "fli.lead.v1"
        assert contract["company"]["domain"] == "speyer-tee.de"
        assert contract["company"]["sku_count"] == 140
        assert contract["fulfillment"]["type"] == "self_fulfilled"
        assert contract["fulfillment"]["monthly_orders_estimate"] == 1200
        assert contract["metadata"]["processing_state"] == "ready_for_export"

        # 2. Geschützte CRM-Felder (z. B. hubspot_owner_id) werden abgelehnt
        bad_map = client.put(
            "/api/v1/crm/field-mappings/hubspot",
            json={
                "mappings": [
                    {
                        "source_path": "company.name",
                        "target_field": "hubspot_owner_id",
                        "enabled": True,
                        "group": "company",
                    }
                ]
            },
        )
        assert bad_map.status_code == 422

        # 3. Custom Properties im Feldmapping aktivieren
        current_map = client.get("/api/v1/crm/field-mappings/hubspot").json()
        for rule in current_map["mappings"]:
            if rule["target_field"] in ("fli_fit_score", "fli_fulfillment_type", "fli_sku_count"):
                rule["enabled"] = True

        upd_map = client.put(
            "/api/v1/crm/field-mappings/hubspot",
            json={"mappings": current_map["mappings"], "include_summary_description": True},
        )
        assert upd_map.status_code == 200

        # 4. Erster Sync schlägt wegen 503 fehl -> processing_state = sync_failed
        fail_sync = client.post(f"/api/v1/crm/entities/{entity_id}/sync?provider=hubspot")
        assert fail_sync.status_code == 200
        assert fail_sync.json()["sync_status"] == "failed"

        contract_failed = client.get(f"/api/v1/crm/leads/{entity_id}/contract").json()
        assert contract_failed["metadata"]["processing_state"] == "sync_failed"

        # 5. Retry-Failed überträgt erfolgreich inkl. gemappter Custom Properties
        hubspot_state["fail_next"] = False
        retry_resp = client.post("/api/v1/crm/retry-failed?provider=hubspot")
        assert retry_resp.status_code == 200
        assert retry_resp.json()["created"] == 1
        assert retry_resp.json()["failed"] == 0

        sent_props = hubspot_state["last_props"]
        assert sent_props["domain"] == "speyer-tee.de"
        assert sent_props["fli_fulfillment_type"] == "self_fulfilled"
        assert sent_props["fli_sku_count"] == "140"
        assert "fli_fit_score" in sent_props
        assert "hubspot_owner_id" not in sent_props

        contract_synced = client.get(f"/api/v1/crm/leads/{entity_id}/contract").json()
        assert contract_synced["metadata"]["processing_state"] == "synced"
