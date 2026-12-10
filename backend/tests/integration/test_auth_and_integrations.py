from fastapi.testclient import TestClient
import pytest
from sqlalchemy import text

from app.auth.service import (
    get_active_dataforseo_credentials_from_db,
    get_active_hubspot_token_from_db,
)
from app.db.session import SessionLocal
from app.main import create_app


@pytest.fixture(autouse=True)
def clean_auth_tables() -> None:
    with SessionLocal() as db:
        db.execute(
            text(
                """
                TRUNCATE TABLE
                    intelligence.app_integrations,
                    intelligence.user_sessions,
                    intelligence.users
                RESTART IDENTITY CASCADE;
                """
            )
        )
        db.commit()


def test_register_login_profile_and_hubspot_integration_flow() -> None:
    app = create_app()
    with TestClient(app) as client:
        # 1. Nicht angemeldet -> 401
        assert client.get("/api/v1/auth/me").status_code == 401
        assert client.get("/api/v1/integrations").status_code == 401

        # 2. Registrierung setzt HttpOnly Session-Cookie
        reg = client.post(
            "/api/v1/auth/register",
            json={
                "email": "simon@weber-simon.de",
                "full_name": "Simon Weber",
                "company_name": "Weber-Simon Fulfillment",
                "password": "super-secure-password",
            },
        )
        assert reg.status_code == 201
        assert reg.json()["email"] == "simon@weber-simon.de"

        # 3. Profil lesen & aktualisieren
        me = client.get("/api/v1/auth/me")
        assert me.status_code == 200
        assert me.json()["full_name"] == "Simon Weber"

        upd = client.patch(
            "/api/v1/auth/me",
            json={"full_name": "Simon Weber-Test", "company_name": "WS Fulfillment GmbH"},
        )
        assert upd.status_code == 200
        assert upd.json()["full_name"] == "Simon Weber-Test"

        # 4. HubSpot-Integration verbinden -> Token wird maskiert ausgeliefert, aber intern nutzbar
        int_list = client.get("/api/v1/integrations")
        assert int_list.status_code == 200
        providers = {i["provider"]: i for i in int_list.json()}
        assert "hubspot" in providers
        assert providers["hubspot"]["is_connected"] is False

        conn = client.put(
            "/api/v1/integrations/hubspot",
            json={"access_token": "pat-eu1-secret-token-9876"},
        )
        assert conn.status_code == 200
        conn_data = conn.json()
        assert conn_data["is_connected"] is True
        assert conn_data["masked_token"] == "pat-eu••••9876"
        assert "secret" not in str(conn_data)

        with SessionLocal() as db:
            assert get_active_hubspot_token_from_db(db) == "pat-eu1-secret-token-9876"

        # 5. DataForSEO-Integration (Login + API-Passwort) verbinden & prüfen
        dfs_conn = client.put(
            "/api/v1/integrations/dataforseo",
            json={
                "login": "api@weber-simon.de",
                "access_token": "dfs-super-secret-pass-4321",
            },
        )
        assert dfs_conn.status_code == 200
        dfs_data = dfs_conn.json()
        assert dfs_data["is_connected"] is True
        assert dfs_data["login"] == "api@weber-simon.de"
        assert dfs_data["masked_token"] == "dfs-su••••4321"
        with SessionLocal() as db:
            assert get_active_dataforseo_credentials_from_db(db) == (
                "api@weber-simon.de",
                "dfs-super-secret-pass-4321",
            )

        # Pipeline-Status meldet dataforseo_connected = True
        pipe_status = client.get("/api/v1/pipeline/status")
        assert pipe_status.status_code == 200
        assert pipe_status.json()["dataforseo_connected"] is True

        # 6. Integration trennen
        disc = client.delete("/api/v1/integrations/hubspot")
        assert disc.status_code == 204
        with SessionLocal() as db:
            assert get_active_hubspot_token_from_db(db) is None

        # 7. Logout & erneuter Login
        assert client.post("/api/v1/auth/logout").status_code == 204
        assert client.get("/api/v1/auth/me").status_code == 401

        login_bad = client.post(
            "/api/v1/auth/login",
            json={"email": "simon@weber-simon.de", "password": "wrong-password"},
        )
        assert login_bad.status_code == 401

        login_ok = client.post(
            "/api/v1/auth/login",
            json={"email": "simon@weber-simon.de", "password": "super-secure-password"},
        )
        assert login_ok.status_code == 200
        assert client.get("/api/v1/auth/me").status_code == 200
