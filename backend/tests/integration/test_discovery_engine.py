from datetime import datetime, timedelta, timezone
from decimal import Decimal

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import text

from app.api.deps import get_discovery_provider_registry
from app.db.session import SessionLocal
from app.discovery import DiscoveryProviderRegistry, DiscoveryResult
from app.discovery.providers import MockDiscoveryProvider
from app.discovery.repository import DiscoveryRepository
from app.main import create_app


@pytest.fixture
def mock_provider() -> MockDiscoveryProvider:
    return MockDiscoveryProvider(
        code="mock",
        cost_per_request=Decimal("0.002000"),
        cost_currency="EUR",
    )


@pytest.fixture
def discovery_client(mock_provider: MockDiscoveryProvider) -> TestClient:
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

    registry = DiscoveryProviderRegistry()
    registry.register(mock_provider)

    app = create_app()
    app.dependency_overrides[get_discovery_provider_registry] = lambda: registry
    with TestClient(app) as client:
        yield client


def test_identical_query_is_not_duplicated(discovery_client: TestClient) -> None:
    payload = {
        "provider_code": "mock",
        "category": "Naturkosmetik",
        "region": "Mannheim",
        "intent": "Onlineshop",
    }
    first = discovery_client.post("/api/v1/discovery/queries", json=payload)
    assert first.status_code == 201
    body1 = first.json()
    assert body1["created"] is True
    assert body1["query"]["query_text"] == "Naturkosmetik Mannheim Onlineshop"

    second = discovery_client.post(
        "/api/v1/discovery/queries",
        json={
            "provider_code": "mock",
            "query_text": "  naturkosmetik   mannheim onlineshop ",
        },
    )
    assert second.status_code == 200
    body2 = second.json()
    assert body2["created"] is False
    assert body2["query"]["public_id"] == body1["query"]["public_id"]


def test_batch_generate_queries_deduplicates_existing(discovery_client: TestClient) -> None:
    res1 = discovery_client.post(
        "/api/v1/discovery/queries/generate",
        json={
            "provider_code": "mock",
            "categories": ["Kerzen", "Tierbedarf"],
            "regions": ["Speyer"],
            "intents": ["Onlineshop", "Shop"],
        },
    )
    assert res1.status_code == 201
    assert res1.json()["created_count"] == 4
    assert res1.json()["existing_count"] == 0

    res2 = discovery_client.post(
        "/api/v1/discovery/queries/generate",
        json={
            "provider_code": "mock",
            "categories": ["Kerzen"],
            "regions": ["Speyer"],
            "intents": ["Onlineshop", "online kaufen"],
        },
    )
    assert res2.status_code == 201
    assert res2.json()["created_count"] == 1
    assert res2.json()["existing_count"] == 1


def test_due_query_claiming_respects_schedule_and_skip_locked(
    discovery_client: TestClient,
) -> None:
    q1 = discovery_client.post(
        "/api/v1/discovery/queries",
        json={"provider_code": "mock", "query_text": "Query Faellig 1", "priority": 80},
    ).json()["query"]
    q2 = discovery_client.post(
        "/api/v1/discovery/queries",
        json={"provider_code": "mock", "query_text": "Query Zukunft", "priority": 90},
    ).json()["query"]

    # Query 2 in die Zukunft verschieben -> darf nicht selektiert werden
    future = datetime.now(timezone.utc) + timedelta(hours=12)
    with SessionLocal() as db:
        db.execute(
            text("UPDATE registry.discovery_queries SET next_run_at = :ts WHERE public_id = :pid"),
            {"ts": future, "pid": q2["public_id"]},
        )
        db.commit()

    # Zwei parallele DB-Sessions prüfen SKIP LOCKED
    with SessionLocal() as db1, SessionLocal() as db2:
        repo1 = DiscoveryRepository(db1)
        repo2 = DiscoveryRepository(db2)

        claimed1 = repo1.claim_due_queries(limit=5)
        claimed2 = repo2.claim_due_queries(limit=5)

        assert [str(q.public_id) for q in claimed1] == [q1["public_id"]]
        assert claimed2 == []
        db1.commit()
        db2.commit()


def test_full_discovery_run_persists_domains_deduplicates_and_tracks_cost(
    discovery_client: TestClient,
    mock_provider: MockDiscoveryProvider,
) -> None:
    mock_provider.set_results_for_query(
        "Naturkosmetik Speyer Onlineshop",
        [
            DiscoveryResult(
                url="https://www.pfalz-seife.de/shop",
                title="Pfalz Seife Shop",
                snippet="Handgemachte Naturseifen",
                provider="mock",
            ),
            DiscoveryResult(
                url="https://www.pfalz-seife.de/impressum",
                title="Impressum Pfalz Seife",
                provider="mock",
            ),
            DiscoveryResult(
                url="https://speyer-cosmetics.myshopify.com/collections/all",
                title="Speyer Cosmetics",
                provider="mock",
            ),
            DiscoveryResult(
                url="http://127.0.0.1/invalid-local-url",
                title="Ungültige lokale IP",
                provider="mock",
            ),
        ],
    )

    created = discovery_client.post(
        "/api/v1/discovery/queries",
        json={
            "provider_code": "mock",
            "category": "Naturkosmetik",
            "region": "Speyer",
            "intent": "Onlineshop",
        },
    ).json()["query"]

    run_resp = discovery_client.post(
        f"/api/v1/discovery/queries/{created['public_id']}/run",
        json={"depth": 10},
    )
    assert run_resp.status_code == 200
    run_data = run_resp.json()

    assert run_data["status"] == "completed"
    assert run_data["results_received"] == 4
    assert run_data["urls_received"] == 3
    assert run_data["unique_domains_found"] == 2
    assert run_data["new_domains_created"] == 2
    assert Decimal(run_data["request_cost"]) == Decimal("0.002000")

    # Zweiter Lauf mit denselben Domains -> 0 neue Domains, Kosten & Runs steigen exakt
    run_resp_2 = discovery_client.post(
        f"/api/v1/discovery/queries/{created['public_id']}/run",
        json={"depth": 10},
    )
    assert run_resp_2.status_code == 200
    assert run_resp_2.json()["new_domains_created"] == 0

    queries = discovery_client.get("/api/v1/discovery/queries").json()
    assert len(queries) == 1
    q_stats = queries[0]
    assert q_stats["total_runs"] == 2
    assert q_stats["total_results"] == 8
    assert q_stats["total_domains"] == 4
    assert q_stats["total_new_domains"] == 2
    assert Decimal(q_stats["total_cost"]) == Decimal("0.004000")
    assert Decimal(q_stats["kpis"]["cost_per_new_domain"]) == Decimal("0.0020")
    assert Decimal(q_stats["kpis"]["new_domain_yield_per_100_results"]) == Decimal("25.00")


def test_discovery_run_records_provider_failure_cleanly(
    discovery_client: TestClient,
    mock_provider: MockDiscoveryProvider,
) -> None:
    mock_provider.set_failure_for_query("Fehler Query", "timeout")

    created = discovery_client.post(
        "/api/v1/discovery/queries",
        json={"provider_code": "mock", "query_text": "Fehler Query"},
    ).json()["query"]

    run_resp = discovery_client.post(f"/api/v1/discovery/queries/{created['public_id']}/run")
    assert run_resp.status_code == 200
    body = run_resp.json()
    assert body["status"] == "failed"
    assert body["error_details"]["error_type"] == "DiscoveryProviderTimeoutError"
    assert body["error_details"]["retryable"] is True