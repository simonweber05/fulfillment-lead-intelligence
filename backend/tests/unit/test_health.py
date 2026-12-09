from fastapi.testclient import TestClient

from app.api import health as health_module


def test_liveness_returns_200(client: TestClient) -> None:
    response = client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "alive"}
    assert "X-Request-ID" in response.headers


def test_readiness_returns_200_when_db_ok(
    client: TestClient,
    monkeypatch,
) -> None:
    monkeypatch.setattr(health_module, "check_database_ready", lambda: True)
    response = client.get("/health/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "database": "ok"}


def test_readiness_returns_503_when_db_unreachable(
    client: TestClient,
    monkeypatch,
) -> None:
    monkeypatch.setattr(health_module, "check_database_ready", lambda: False)
    response = client.get("/health/ready")
    assert response.status_code == 503
    assert response.json() == {"status": "not_ready", "database": "unreachable"}
