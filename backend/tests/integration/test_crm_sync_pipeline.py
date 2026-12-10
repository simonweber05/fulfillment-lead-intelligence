import json

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import text

from app.api.deps import get_crm_connector_registry, get_safe_http_client
from app.crawler.safe_client import SafeHttpClient
from app.crm import CrmConnectorRegistry, HubSpotCrmAdapter
from app.db.session import SessionLocal
from app.main import create_app


@pytest.fixture(autouse=True)
def clean_all_schemas() -> None:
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


def test_crm_sync_qualified_deduplicates_idempotently_and_logs_status() -> None:
    def website_handler(request: httpx.Request) -> httpx.Response:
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
                        "Geschäftsführer: Simon Weber, "
                        "67346 Speyer, Amtsgericht Ludwigshafen HRB 70111, "
                        "USt-IdNr. DE321654987, E-Mail: info@pfalz-kerzen-shop.de</body></html>"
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
                text="<html><body><h1>Steuerberatung</h1></body></html>",
            )
        return httpx.Response(404)

    hubspot_store: dict[str, dict] = {}
    hubspot_call_count = 0

    def hubspot_handler(request: httpx.Request) -> httpx.Response:
        nonlocal hubspot_call_count
        hubspot_call_count += 1
        body = json.loads(request.content.decode("utf-8"))

        if request.url.path == "/crm/v3/objects/companies/search":
            domain_val = body["filterGroups"][0]["filters"][0]["value"]
            if domain_val in hubspot_store:
                return httpx.Response(
                    200,
                    json={"total": 1, "results": [{"id": hubspot_store[domain_val]["id"]}]},
                )
            return httpx.Response(200, json={"total": 0, "results": []})

        if request.url.path == "/crm/v3/objects/companies" and request.method == "POST":
            props = body["properties"]
            new_id = f"hs-{len(hubspot_store) + 1}"
            hubspot_store[props["domain"]] = {"id": new_id, "properties": props}
            return httpx.Response(201, json={"id": new_id})

        if request.url.path.startswith("/crm/v3/objects/companies/") and request.method == "PATCH":
            obj_id = request.url.path.rsplit("/", 1)[-1]
            props = body["properties"]
            hubspot_store[props["domain"]] = {"id": obj_id, "properties": props}
            return httpx.Response(200, json={"id": obj_id})

        return httpx.Response(404)

    crm_registry = CrmConnectorRegistry()
    crm_registry.register(
        HubSpotCrmAdapter(
            access_token="test-hubspot-token",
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
        # 1. Zwei Domains registrieren & anreichern (1x Tier A qualifiziert, 1x disqualified)
        shop = client.post(
            "/api/v1/domains",
            json={"url": "https://www.pfalz-kerzen-shop.de/"},
        ).json()
        non_shop = client.post(
            "/api/v1/domains",
            json={"url": "https://www.kanzlei-speyer-test.de/"},
        ).json()

        assert (
            client.post(
                f"/api/v1/pipeline/entities/{shop['web_entity']['public_id']}/enrich"
            ).json()["tier"]
            == "A"
        )
        assert (
            client.post(
                f"/api/v1/pipeline/entities/{non_shop['web_entity']['public_id']}/enrich"
            ).json()["tier"]
            == "disqualified"
        )

        # 2. Erster CRM-Sync -> nur der qualifizierte A-Lead wird angelegt
        sync_1 = client.post("/api/v1/crm/sync-qualified", json={"provider": "hubspot"})
        assert sync_1.status_code == 200
        body_1 = sync_1.json()
        assert body_1["processed"] == 1
        assert body_1["created"] == 1
        assert body_1["updated"] == 0
        assert body_1["skipped"] == 0
        assert body_1["failed"] == 0
        assert body_1["items"][0]["external_object_id"] == "hs-1"
        assert body_1["items"][0]["sync_status"] == "synced"
        assert body_1["items"][0]["last_action"] == "created"
        calls_after_first = hubspot_call_count
        assert calls_after_first == 2

        # 3. Zweiter CRM-Sync ohne Änderungen -> idempotent übersprungen (0 neue HTTP-Calls)
        sync_2 = client.post("/api/v1/crm/sync-qualified", json={"provider": "hubspot"})
        assert sync_2.status_code == 200
        body_2 = sync_2.json()
        assert body_2["processed"] == 1
        assert body_2["created"] == 0
        assert body_2["skipped"] == 1
        assert hubspot_call_count == calls_after_first

        # 4. Force-Resync -> erkennt bestehende Domain in HubSpot und führt PATCH-Update aus
        sync_3 = client.post(
            "/api/v1/crm/sync-qualified",
            json={"provider": "hubspot", "force_resync": True},
        )
        assert sync_3.status_code == 200
        body_3 = sync_3.json()
        assert body_3["updated"] == 1
        assert body_3["items"][0]["external_object_id"] == "hs-1"
        assert body_3["items"][0]["last_action"] == "updated"

        # 5. Protokollierte Sync-Records abrufen
        records_resp = client.get("/api/v1/crm/sync-records?provider=hubspot&status=synced")
        assert records_resp.status_code == 200
        records = records_resp.json()
        assert len(records) == 1
        assert records[0]["registrable_domain"] == "pfalz-kerzen-shop.de"

        # 6. Unbekannter Provider -> 422
        bad_provider = client.post("/api/v1/crm/sync-qualified", json={"provider": "unknown"})
        assert bad_provider.status_code == 422
