from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import text

from app.db.session import SessionLocal
from app.main import create_app


@pytest.fixture(autouse=True)
def clean_registry_tables() -> None:
    with SessionLocal() as db:
        db.execute(text("TRUNCATE TABLE registry.domains RESTART IDENTITY CASCADE;"))
        db.commit()


def test_t3_1_and_t3_2_new_domain_and_second_url_deduplication(client: TestClient) -> None:
    first = client.post(
        "/api/v1/domains",
        json={"url": "https://www.beispiel-shop.de/products/kerze-1?utm_source=test"},
    )
    assert first.status_code == 201
    body1 = first.json()
    assert body1["created_domain"] is True
    assert body1["created_web_entity"] is True
    assert body1["domain"]["registrable_domain"] == "beispiel-shop.de"
    assert body1["domain"]["discovery_count"] == 1
    assert body1["web_entity"]["entity_key"] == "www.beispiel-shop.de"

    second = client.post(
        "/api/v1/domains",
        json={"url": "https://www.beispiel-shop.de/collections/alle"},
    )
    assert second.status_code == 200
    body2 = second.json()
    assert body2["created_domain"] is False
    assert body2["created_web_entity"] is False
    assert body2["domain"]["public_id"] == body1["domain"]["public_id"]
    assert body2["domain"]["discovery_count"] == 2
    assert body2["web_entity"]["discovery_count"] == 2


def test_hosted_platform_myshopify_shares_domain_but_separates_web_entities(
    client: TestClient,
) -> None:
    resp_a = client.post(
        "/api/v1/domains",
        json={"url": "https://shop-a.myshopify.com/products/seife"},
    )
    resp_b = client.post(
        "/api/v1/domains",
        json={"url": "https://shop-b.myshopify.com/"},
    )

    assert resp_a.status_code == 201
    assert resp_b.status_code == 200

    data_a = resp_a.json()
    data_b = resp_b.json()

    # Gemeinsame DNS-Domain myshopify.com
    assert data_a["domain"]["registrable_domain"] == "myshopify.com"
    assert data_a["domain"]["public_id"] == data_b["domain"]["public_id"]
    assert data_b["domain"]["discovery_count"] == 2

    # Getrennte Shop-Entitäten
    assert data_a["web_entity"]["entity_key"] == "shop-a.myshopify.com"
    assert data_b["web_entity"]["entity_key"] == "shop-b.myshopify.com"
    assert data_a["web_entity"]["public_id"] != data_b["web_entity"]["public_id"]

    detail = client.get(f"/api/v1/domains/{data_a['domain']['public_id']}")
    assert detail.status_code == 200
    assert len(detail.json()["web_entities"]) == 2


def test_t3_4_parallel_requests_for_same_domain_create_single_row() -> None:
    app = create_app()

    def worker(idx: int) -> int:
        with TestClient(app) as local_client:
            res = local_client.post(
                "/api/v1/domains",
                json={"url": f"https://www.parallel-shop.de/produkt/{idx}"},
            )
            return res.status_code

    with ThreadPoolExecutor(max_workers=10) as pool:
        statuses = list(pool.map(worker, range(25)))

    assert all(code in (200, 201) for code in statuses)
    assert statuses.count(201) == 1
    assert statuses.count(200) == 24

    with SessionLocal() as db:
        domain_count = db.execute(
            text("SELECT COUNT(*) FROM registry.domains WHERE registrable_domain = 'parallel-shop.de'")
        ).scalar_one()
        discovery_sum = db.execute(
            text(
                "SELECT discovery_count FROM registry.domains "
                "WHERE registrable_domain = 'parallel-shop.de'"
            )
        ).scalar_one()
        assert domain_count == 1
        assert discovery_sum == 25


def test_t3_5_invalid_or_local_url_returns_422_without_db_write(client: TestClient) -> None:
    bad = client.post("/api/v1/domains", json={"url": "http://127.0.0.1/admin"})
    assert bad.status_code == 422

    listed = client.get("/api/v1/domains")
    assert listed.status_code == 200
    assert listed.json()["total"] == 0


def test_t3_6_exclusion_blocks_claim_and_can_be_revoked(client: TestClient) -> None:
    created = client.post("/api/v1/domains", json={"url": "https://sperr-test.de/"})
    domain_id = created.json()["domain"]["public_id"]

    excl = client.post(
        f"/api/v1/domains/{domain_id}/exclusions",
        json={
            "scope": "all",
            "reason_code": "competitor",
            "reason_text": "Anderer 3PL-Anbieter",
            "created_by": "simon.weber",
        },
    )
    assert excl.status_code == 201
    excl_public_id = excl.json()["public_id"]

    # Gesperrte Domain darf nicht von Analysis-Workern geclaimt werden
    with SessionLocal() as db:
        claimed = db.execute(
            text("SELECT * FROM registry.claim_domains_for_analysis(10)")
        ).fetchall()
        assert claimed == []

    # Sperre wieder aufheben
    revoked = client.post(
        f"/api/v1/exclusions/{excl_public_id}/revoke",
        json={"revoked_by": "simon.weber"},
    )
    assert revoked.status_code == 200
    assert revoked.json()["revoked_by"] == "simon.weber"

    detail = client.get(f"/api/v1/domains/{domain_id}")
    assert detail.json()["lifecycle_status"] == "discovered"