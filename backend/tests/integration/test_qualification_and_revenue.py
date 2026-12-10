from decimal import Decimal

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import text

from app.api.deps import get_safe_http_client
from app.crawler.safe_client import SafeHttpClient
from app.db.session import SessionLocal
from app.main import create_app


@pytest.fixture(autouse=True)
def clean_tables() -> None:
    with SessionLocal() as db:
        db.execute(
            text(
                """
                TRUNCATE TABLE
                    intelligence.pricing_configs,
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


def test_pricing_config_and_manual_qualification_overrides_recalculate_scores() -> None:
    def http_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/":
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html; charset=utf-8"},
                text=(
                    '<html><head><script src="https://cdn.shopify.com/s/files/1/a.js"></script></head>'
                    "<body><h1>Deko Shop</h1><p>19,90 € inkl. MwSt. In den Warenkorb</p>"
                    '<a href="/impressum">Impressum</a></body></html>'
                ),
            )
        if request.url.path == "/impressum":
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html; charset=utf-8"},
                text=(
                    "<html><body>Deko Rhein GmbH, Geschäftsführer: Anna Klein, "
                    "67346 Speyer, HRB 11223, USt-IdNr. DE111222333, "
                    "E-Mail: hallo@deko-rhein.de</body></html>"
                ),
            )
        return httpx.Response(404)

    safe_client = SafeHttpClient(
        ip_resolver=lambda _host: ["93.184.216.34"],
        transport=httpx.MockTransport(http_handler),
    )

    app = create_app()
    app.dependency_overrides[get_safe_http_client] = lambda: safe_client

    with TestClient(app) as client:
        # 1. Preismodell abrufen & anpassen
        pricing_get = client.get("/api/v1/scoring/pricing-config")
        assert pricing_get.status_code == 200
        assert Decimal(pricing_get.json()["pick_pack_fee_eur"]) == Decimal("2.50")

        pricing_put = client.put(
            "/api/v1/scoring/pricing-config",
            json={
                "working_days_per_month": 22,
                "pick_pack_fee_eur": "2.50",
                "monthly_storage_fee_eur": "30.00",
                "monthly_base_fee_eur": "0.00",
            },
        )
        assert pricing_put.status_code == 200

        # 2. Shop registrieren & anreichern (Fulfillment + Volumen anfangs unbekannt)
        reg = client.post("/api/v1/domains", json={"url": "https://www.deko-rhein.de/"}).json()
        entity_id = reg["web_entity"]["public_id"]

        enrich = client.post(f"/api/v1/pipeline/entities/{entity_id}/enrich")
        assert enrich.status_code == 200

        before_score = client.get(f"/api/v1/scoring/entities/{entity_id}/score").json()
        assert before_score["estimated_monthly_revenue_eur"] is None
        assert Decimal(before_score["fit_score"]) < Decimal("50.00")

        # 3. Manuelle Korrektur (1200 Bestellungen/Monat + 180 SKUs + Eigenversand) -> Auto-Rescore
        qual_resp = client.patch(
            f"/api/v1/scoring/entities/{entity_id}/qualification",
            json={
                "overrides": {
                    "fulfillment_status": "self_fulfilled",
                    "estimated_monthly_orders": 1200,
                    "estimated_sku_count": 180,
                    "warehouse_type": "own_warehouse",
                },
                "rescore": True,
            },
        )
        assert qual_resp.status_code == 200
        qual_data = qual_resp.json()
        assert qual_data["score"] is not None
        # 1200 * 2.50 + 30.00 = 3030.00 EUR
        assert Decimal(qual_data["score"]["estimated_monthly_revenue_eur"]) == Decimal("3030.00")
        assert qual_data["score"]["estimated_monthly_parcels"] == 1200
        assert Decimal(qual_data["score"]["fit_score"]) > Decimal(before_score["fit_score"])
        assert Decimal(qual_data["score"]["confidence_score"]) > Decimal(
            before_score["confidence_score"]
        )

        # 4. Lead-Listing liefert Monatsbestellungen & SKUs zurück
        listed = client.get("/api/v1/scoring/leads").json()
        assert listed["total"] == 1
        assert listed["items"][0]["estimated_monthly_orders"] == 1200
        assert listed["items"][0]["monthly_order_range"] == "500_1500"
        assert listed["items"][0]["estimated_sku_count"] == 180
        assert Decimal(listed["items"][0]["estimated_monthly_revenue_eur"]) == Decimal("3030.00")

        # 5. Re-Extraktion darf manuelle Korrekturen nicht überschreiben
        re_ext = client.post(f"/api/v1/extraction/entities/{entity_id}/extract")
        assert re_ext.status_code == 200
        profile = re_ext.json()
        assert profile["fulfillment_status"] == "self_fulfilled"
        assert profile["estimated_monthly_orders"] == 1200
        assert profile["monthly_order_range"] == "500_1500"
        assert profile["estimated_sku_count"] == 180

        # 6. Batch rescore-all bewertet alle Profile sofort mit aktuellem ICP/Preismodell neu
        rescore_all = client.post("/api/v1/scoring/rescore-all")
        assert rescore_all.status_code == 200
        assert rescore_all.json()["rescored_count"] == 1
