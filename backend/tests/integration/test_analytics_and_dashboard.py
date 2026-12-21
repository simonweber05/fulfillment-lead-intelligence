from decimal import Decimal

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import text

from app.api.deps import get_discovery_provider_registry, get_safe_http_client
from app.crawler.safe_client import SafeHttpClient
from app.db.session import SessionLocal
from app.discovery import DiscoveryProviderRegistry, DiscoveryResult
from app.discovery.providers import MockDiscoveryProvider
from app.main import create_app


@pytest.fixture(autouse=True)
def clean_all_schemas() -> None:
    with SessionLocal() as db:
        db.execute(
            text(
                """
                TRUNCATE TABLE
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
                VALUES ('mock', 'Mock Provider', 'other')
                ON CONFLICT (code) DO NOTHING;
                """
            )
        )
        db.commit()


def test_analytics_overview_aggregates_funnel_tiers_platforms_and_cpql() -> None:
    mock_provider = MockDiscoveryProvider(
        code="mock",
        cost_per_request=Decimal("0.002000"),
        cost_currency="USD",
    )
    mock_provider.set_results_for_query(
        "Naturkerzen Speyer Onlineshop",
        [
            DiscoveryResult(
                url="https://www.pfalz-kerzen-shop.de/",
                title="Pfalz Kerzen Shop",
                provider="mock",
            ),
            DiscoveryResult(
                url="https://www.kanzlei-speyer-test.de/",
                title="Kanzlei Speyer",
                provider="mock",
            ),
        ],
    )
    registry = DiscoveryProviderRegistry()
    registry.register(mock_provider)

    def http_handler(request: httpx.Request) -> httpx.Response:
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
                        <h1>Handgegossene Sojakerzen</h1>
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
                        "Wormser Landstr. 5, 67346 Speyer, Amtsgericht Ludwigshafen HRB 70111, "
                        "USt-IdNr. DE321654987, Telefon: +49 6232 987654, "
                        "E-Mail: info@pfalz-kerzen-shop.de</body></html>"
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
                text=(
                    "<html><head><title>Kanzlei Speyer</title></head>"
                    "<body><h1>Steuerberatung in Speyer</h1>"
                    "<p>Jahresabschlüsse für den Mittelstand.</p></body></html>"
                ),
            )

        return httpx.Response(404)

    safe_client = SafeHttpClient(
        ip_resolver=lambda _host: ["93.184.216.34"],
        transport=httpx.MockTransport(http_handler),
    )

    app = create_app()
    app.dependency_overrides[get_discovery_provider_registry] = lambda: registry
    app.dependency_overrides[get_safe_http_client] = lambda: safe_client

    with TestClient(app) as client:
        # Leerer Ausgangszustand: CPQL ist null
        empty_resp = client.get("/api/v1/analytics/overview")
        assert empty_resp.status_code == 200
        empty_data = empty_resp.json()
        assert empty_data["domains_total"] == 0
        assert empty_data["qualified_leads_total"] == 0
        assert empty_data["cost_per_qualified_lead"] is None
        assert empty_data["top_platforms"] == []

        # Discovery-Lauf + vollständige Pipeline für beide Entities
        q_resp = client.post(
            "/api/v1/discovery/queries",
            json={
                "provider_code": "mock",
                "category": "Naturkerzen",
                "region": "Speyer",
                "intent": "Onlineshop",
            },
        )
        assert q_resp.status_code == 201
        query_id = q_resp.json()["query"]["public_id"]

        run_resp = client.post(f"/api/v1/discovery/queries/{query_id}/run")
        assert run_resp.status_code == 200

        domains = client.get("/api/v1/domains").json()["items"]
        for item in domains:
            entity_id = item["web_entities"][0]["public_id"]
            enrich_resp = client.post(f"/api/v1/pipeline/entities/{entity_id}/enrich")
            assert enrich_resp.status_code == 200
            assert enrich_resp.json()["status"] == "completed"

        # Aggregierte Funnel-KPIs prüfen
        overview_resp = client.get("/api/v1/analytics/overview")
        assert overview_resp.status_code == 200
        data = overview_resp.json()

        assert data["domains_total"] == 2
        assert data["domains_active"] == 2
        assert data["domains_unreachable"] == 0
        assert data["domains_excluded"] == 0
        assert data["entities_crawled"] == 2
        assert data["entities_profiled"] == 2
        assert data["shops_detected"] == 1
        assert data["leads_by_tier"] == {
            "A": 1,
            "B": 0,
            "C": 0,
            "D": 0,
            "disqualified": 1,
        }
        assert data["qualified_leads_total"] == 1
        assert data["discovery_runs_total"] == 1
        assert Decimal(data["discovery_total_cost_usd"]) == Decimal("0.002000")
        assert Decimal(data["cost_per_qualified_lead"]) == Decimal("0.0020")
        assert data["top_platforms"] == [{"platform": "shopify", "count": 1}]

        # Freitext-Suche nach Domain/Name/Stadt
        search_hit = client.get("/api/v1/scoring/leads", params={"search": "kerzen"})
        assert search_hit.status_code == 200
        assert search_hit.json()["total"] == 1
        hit_item = search_hit.json()["items"][0]
        assert hit_item["registrable_domain"] == "pfalz-kerzen-shop.de"
        assert "+49 6232 987654" in hit_item["contact_phones"]
        assert "decision_makers_count" in hit_item

        search_miss = client.get("/api/v1/scoring/leads", params={"search": "nichtexistentxyz"})
        assert search_miss.status_code == 200
        assert search_miss.json()["total"] == 0


def test_dashboard_serves_html_ui() -> None:
    app = create_app()
    with TestClient(app) as client:
        root_resp = client.get("/", follow_redirects=False)
        assert root_resp.status_code == 302
        assert root_resp.headers["location"] == "/dashboard"

        resp = client.get("/dashboard")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/html")
        assert "Fulfillment Lead Intelligence" in resp.text
        assert "/api/v1/saas/overview" in resp.text
        assert "/api/v1/saas/shops/export/csv" in resp.text
        assert "/api/v1/saas/admin/pipeline/enqueue-unanalyzed" in resp.text
        assert "/api/v1/saas/admin/tenants" in resp.text
        assert "leads-search-input" in resp.text
        assert "active-filter-chips" in resp.text
        assert 'id="tab-btn-profile"' not in resp.text
        assert 'id="btn-header-profile"' in resp.text
        assert 'id="tab-btn-admin"' in resp.text
        assert "bulk-action-bar" in resp.text
        assert "btn-bulk-crm" in resp.text
        assert "btn-bulk-exclude" in resp.text
        assert "confirm-modal-backdrop" in resp.text
        assert "toast-close" in resp.text
        assert "queue-progress-track" in resp.text
        assert "live-pulse-dot" in resp.text
        assert "view-mode-toggle" in resp.text
        assert "leads-compact-table" in resp.text
        assert "skeleton-card" in resp.text
        assert "setButtonLoading" in resp.text
        assert "score-meter-track" in resp.text
        assert "contact-badges" in resp.text
        assert "copy-btn" in resp.text
        assert "closeLeadDrawer" in resp.text
        assert 'aria-label="Schließen (Esc)"' in resp.text
        assert "btn-theme-toggle" in resp.text
        assert 'data-theme="dark"' in resp.text
        assert "btn-forgot-password-link" in resp.text
        assert "auth-form-forgot" in resp.text
        assert "auth-form-reset" in resp.text
        assert "password-change-form" in resp.text
        assert "/api/v1/saas/auth/forgot-password" in resp.text
        assert "/api/v1/saas/auth/reset-password" in resp.text
        assert "/api/v1/saas/auth/change-password" in resp.text
        assert "/api/v1/saas/auth/change-email" in resp.text
        assert "/api/v1/saas/auth/delete-account" in resp.text
        assert "/api/v1/saas/auth/sessions" in resp.text
        assert "pwd-meter" in resp.text
        assert "pwd-toggle-btn" in resp.text
