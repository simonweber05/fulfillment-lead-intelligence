from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select, text

from app.auth.rate_limit import auth_rate_limiter
from app.auth.security import SESSION_COOKIE_NAME
from app.auth.service import (
    get_active_dataforseo_credentials_from_db,
    get_active_hubspot_token_from_db,
)
from app.db.models.auth_models import User
from app.db.session import SessionLocal
from app.main import create_app


@pytest.fixture(autouse=True)
def clean_auth_tables() -> None:
    auth_rate_limiter.reset()
    with SessionLocal() as db:
        db.execute(
            text(
                """
                TRUNCATE TABLE
                    intelligence.password_reset_tokens,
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


def test_change_password_keeps_current_session_and_revokes_other_sessions() -> None:
    app = create_app()
    with TestClient(app) as client_a, TestClient(app) as client_b:
        # Unauthentifiziert -> 401
        assert (
            client_a.post(
                "/api/v1/auth/change-password",
                json={
                    "current_password": "old-password-123",
                    "new_password": "new-password-456",
                },
            ).status_code
            == 401
        )

        # Registrieren in Client A + paralleler Login in Client B
        reg = client_a.post(
            "/api/v1/auth/register",
            json={
                "email": "user@weber-simon.de",
                "full_name": "Simon Weber",
                "password": "old-password-123",
            },
        )
        assert reg.status_code == 201

        login_b = client_b.post(
            "/api/v1/auth/login",
            json={"email": "user@weber-simon.de", "password": "old-password-123"},
        )
        assert login_b.status_code == 200
        assert client_b.get("/api/v1/auth/me").status_code == 200

        # Falsches aktuelles Passwort -> 400
        wrong_curr = client_a.post(
            "/api/v1/auth/change-password",
            json={
                "current_password": "wrong-current-pass",
                "new_password": "new-password-456",
            },
        )
        assert wrong_curr.status_code == 400

        # Identisches neues Passwort -> 400
        same_pwd = client_a.post(
            "/api/v1/auth/change-password",
            json={
                "current_password": "old-password-123",
                "new_password": "old-password-123",
            },
        )
        assert same_pwd.status_code == 400

        # Erfolgreiche Passwort-Änderung in Client A
        changed = client_a.post(
            "/api/v1/auth/change-password",
            json={
                "current_password": "old-password-123",
                "new_password": "new-password-456",
            },
        )
        assert changed.status_code == 200

        # Client A bleibt angemeldet, Client B (andere Sitzung) wurde abgemeldet
        assert client_a.get("/api/v1/auth/me").status_code == 200
        assert client_b.get("/api/v1/auth/me").status_code == 401

        # Altes Passwort abgelehnt, neues Passwort funktioniert
        assert (
            client_b.post(
                "/api/v1/auth/login",
                json={"email": "user@weber-simon.de", "password": "old-password-123"},
            ).status_code
            == 401
        )
        assert (
            client_b.post(
                "/api/v1/auth/login",
                json={"email": "user@weber-simon.de", "password": "new-password-456"},
            ).status_code
            == 200
        )


def test_forgot_and_reset_password_local_fallback_and_smtp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.config import settings

    app = create_app()
    with TestClient(app) as client:
        monkeypatch.setattr(settings, "app_env", "local")
        monkeypatch.setattr(settings, "smtp_host", None)

        reg = client.post(
            "/api/v1/auth/register",
            json={
                "email": "reset@weber-simon.de",
                "full_name": "Reset Tester",
                "password": "initial-password-123",
            },
        )
        assert reg.status_code == 201

        # Unbekannte E-Mail verrät nicht, ob Konto existiert (kein dev_reset_token)
        unknown = client.post(
            "/api/v1/auth/forgot-password",
            json={"email": "nobody@weber-simon.de"},
        )
        assert unknown.status_code == 200
        assert unknown.json()["dev_reset_token"] is None

        # 1. Lokaler Fallback ohne SMTP liefert Reset-Token & URL
        forgot_local = client.post(
            "/api/v1/auth/forgot-password",
            json={"email": "reset@weber-simon.de"},
        )
        assert forgot_local.status_code == 200
        local_data = forgot_local.json()
        assert local_data["delivery"] == "local_fallback"
        token = local_data["dev_reset_token"]
        assert token and len(token) >= 32
        assert f"/dashboard?reset_token={token}" in local_data["dev_reset_url"]

        # Ungültiger Token -> 400
        bad_reset = client.post(
            "/api/v1/auth/reset-password",
            json={
                "token": "invalid-reset-token-value-123456",
                "new_password": "reset-password-789",
            },
        )
        assert bad_reset.status_code == 400

        # Gültiger Token -> Passwort zurückgesetzt, bestehende Session invalidiert
        ok_reset = client.post(
            "/api/v1/auth/reset-password",
            json={"token": token, "new_password": "reset-password-789"},
        )
        assert ok_reset.status_code == 200
        assert client.get("/api/v1/auth/me").status_code == 401

        # Token ist Single-Use -> zweiter Versuch schlägt fehl
        reuse_reset = client.post(
            "/api/v1/auth/reset-password",
            json={"token": token, "new_password": "another-password-999"},
        )
        assert reuse_reset.status_code == 400

        # Login mit neuem Passwort klappt
        assert (
            client.post(
                "/api/v1/auth/login",
                json={"email": "reset@weber-simon.de", "password": "reset-password-789"},
            ).status_code
            == 200
        )

        # 2. SMTP-Modus versendet E-Mail und gibt KEINEN dev_reset_token in der API zurück
        sent_messages = []

        class DummySMTP:
            def __init__(self, host: str, port: int, timeout: float) -> None:
                self.host = host
                self.port = port
                self.started_tls = False

            def __enter__(self) -> "DummySMTP":
                return self

            def __exit__(self, *args: object) -> None:
                return None

            def starttls(self) -> None:
                self.started_tls = True

            def login(self, user: str, password: str) -> None:
                return None

            def send_message(self, msg: object) -> None:
                sent_messages.append(msg)

        import smtplib

        monkeypatch.setattr(settings, "smtp_host", "smtp.example.test")
        monkeypatch.setattr(settings, "smtp_use_ssl", False)
        monkeypatch.setattr(settings, "smtp_use_tls", True)
        monkeypatch.setattr(smtplib, "SMTP", DummySMTP)

        forgot_smtp = client.post(
            "/api/v1/auth/forgot-password",
            json={"email": "reset@weber-simon.de"},
        )
        assert forgot_smtp.status_code == 200
        smtp_data = forgot_smtp.json()
        assert smtp_data["delivery"] == "smtp"
        assert smtp_data["dev_reset_token"] is None
        assert smtp_data["dev_reset_url"] is None
        assert len(sent_messages) == 1
        assert sent_messages[0]["To"] == "reset@weber-simon.de"
        assert "/dashboard?reset_token=" in sent_messages[0].get_content()

        # Cooldown verhindert E-Mail-Flutung bei sofortiger Wiederholung
        forgot_smtp_repeat = client.post(
            "/api/v1/auth/forgot-password",
            json={"email": "reset@weber-simon.de"},
        )
        assert forgot_smtp_repeat.status_code == 200
        assert len(sent_messages) == 1


def test_password_strength_lockout_session_management_csrf_and_account_lifecycle() -> None:
    import hashlib

    app = create_app()
    with TestClient(app) as client_a, TestClient(app) as client_b:
        # 1. Schwache Passwörter (NIST SP 800-63B) werden abgelehnt
        for weak_pwd in ["12345678", "password123", "aaaaaaaa", "sec@weber-simon.de"]:
            bad_reg = client_a.post(
                "/api/v1/auth/register",
                json={
                    "email": "sec@weber-simon.de",
                    "full_name": "Security Tester",
                    "password": weak_pwd,
                },
            )
            assert bad_reg.status_code == 422

        reg = client_a.post(
            "/api/v1/auth/register",
            json={
                "email": "sec@weber-simon.de",
                "full_name": "Security Tester",
                "password": "strong-passphrase-2026!",
            },
        )
        assert reg.status_code == 201

        # 2. Security-Header & CSRF-Schutz bei Cookie-authentifizierten Mutationen
        me_resp = client_a.get("/api/v1/auth/me")
        assert me_resp.status_code == 200
        assert me_resp.headers.get("X-Content-Type-Options") == "nosniff"
        assert me_resp.headers.get("X-Frame-Options") == "DENY"
        assert me_resp.headers.get("Cache-Control") == "no-store"

        csrf_blocked = client_a.patch(
            "/api/v1/auth/me",
            headers={"Origin": "https://evil-attacker.example"},
            json={"full_name": "Hacked Name"},
        )
        assert csrf_blocked.status_code == 403

        same_origin_ok = client_a.patch(
            "/api/v1/auth/me",
            headers={"Origin": "http://testserver"},
            json={"full_name": "Verified Name"},
        )
        assert same_origin_ok.status_code == 200

        # 3. Session-Rotation bei Passwort-Änderung entwertet abgegriffenes altes Cookie
        old_token = client_a.cookies.get(SESSION_COOKIE_NAME)
        assert old_token is not None

        rot = client_a.post(
            "/api/v1/auth/change-password",
            json={
                "current_password": "strong-passphrase-2026!",
                "new_password": "rotated-passphrase-2027!",
            },
        )
        assert rot.status_code == 200
        new_token = client_a.cookies.get(SESSION_COOKIE_NAME)
        assert new_token != old_token
        assert client_a.get("/api/v1/auth/me").status_code == 200

        with TestClient(app) as stolen_cookie_client:
            stolen_cookie_client.cookies.set(SESSION_COOKIE_NAME, old_token)
            assert stolen_cookie_client.get("/api/v1/auth/me").status_code == 401

        # 4. Aktive Sitzungen auflisten & gezielt abmelden
        assert (
            client_b.post(
                "/api/v1/auth/login",
                json={
                    "email": "sec@weber-simon.de",
                    "password": "rotated-passphrase-2027!",
                },
            ).status_code
            == 200
        )
        sessions_resp = client_a.get("/api/v1/auth/sessions")
        assert sessions_resp.status_code == 200
        sessions = sessions_resp.json()
        assert len(sessions) == 2
        assert sum(1 for s in sessions if s["is_current"]) == 1
        other_sess_id = next(s["public_id"] for s in sessions if not s["is_current"])

        del_sess = client_a.delete(f"/api/v1/auth/sessions/{other_sess_id}")
        assert del_sess.status_code == 204
        assert client_b.get("/api/v1/auth/me").status_code == 401
        assert len(client_a.get("/api/v1/auth/sessions").json()) == 1

        # 5. Legacy-PBKDF2-Hash (260.000 Iterationen) wird beim Login transparent auf 600.000 gehärtet
        legacy_salt = "a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4"
        legacy_dk = hashlib.pbkdf2_hmac(
            "sha256",
            b"rotated-passphrase-2027!",
            legacy_salt.encode("utf-8"),
            260_000,
        ).hex()
        with SessionLocal() as db:
            u = db.execute(
                select(User).where(User.email == "sec@weber-simon.de")
            ).scalar_one()
            u.password_hash = f"pbkdf2_sha256$260000${legacy_salt}${legacy_dk}"
            db.commit()

        assert (
            client_b.post(
                "/api/v1/auth/login",
                json={
                    "email": "sec@weber-simon.de",
                    "password": "rotated-passphrase-2027!",
                },
            ).status_code
            == 200
        )
        with SessionLocal() as db:
            u = db.execute(
                select(User).where(User.email == "sec@weber-simon.de")
            ).scalar_one()
            assert u.password_hash.startswith("pbkdf2_sha256$600000$")

        # Alle anderen Sitzungen abmelden
        rev_all = client_a.post("/api/v1/auth/sessions/revoke-others")
        assert rev_all.status_code == 200
        assert rev_all.json()["revoked_count"] == 1
        assert client_b.get("/api/v1/auth/me").status_code == 401

        # 6. Account-Lockout nach 5 fehlgeschlagenen Anmeldeversuchen
        for _ in range(4):
            bad = client_b.post(
                "/api/v1/auth/login",
                json={"email": "sec@weber-simon.de", "password": "wrong-attempt"},
            )
            assert bad.status_code == 401

        fifth = client_b.post(
            "/api/v1/auth/login",
            json={"email": "sec@weber-simon.de", "password": "wrong-attempt"},
        )
        assert fifth.status_code == 429
        assert "Retry-After" in fifth.headers

        # Selbst korrektes Passwort bleibt während aktiver Sperre blockiert
        locked_attempt = client_b.post(
            "/api/v1/auth/login",
            json={
                "email": "sec@weber-simon.de",
                "password": "rotated-passphrase-2027!",
            },
        )
        assert locked_attempt.status_code == 429

        # 7. Passwortgeschützte E-Mail-Änderung & DSGVO-Konto-Löschung
        bad_email_change = client_a.post(
            "/api/v1/auth/change-email",
            json={
                "new_email": "updated@weber-simon.de",
                "current_password": "wrong-password",
            },
        )
        assert bad_email_change.status_code == 400

        ok_email_change = client_a.post(
            "/api/v1/auth/change-email",
            json={
                "new_email": "updated@weber-simon.de",
                "current_password": "rotated-passphrase-2027!",
            },
        )
        assert ok_email_change.status_code == 200
        assert ok_email_change.json()["email"] == "updated@weber-simon.de"

        bad_del = client_a.post(
            "/api/v1/auth/delete-account",
            json={"current_password": "wrong-password"},
        )
        assert bad_del.status_code == 400

        ok_del = client_a.post(
            "/api/v1/auth/delete-account",
            json={"current_password": "rotated-passphrase-2027!"},
        )
        assert ok_del.status_code == 204
        assert client_a.get("/api/v1/auth/me").status_code == 401
