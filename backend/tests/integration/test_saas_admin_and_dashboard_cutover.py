from datetime import datetime, timezone
import uuid

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from app.core.config import settings
from app.db.models.saas_models import (
    GlobalContact,
    GlobalShop,
    compute_contact_dedup_key,
)
from app.db.rls import admin_list_tenants_directory
from app.db.session import SessionLocal
from app.main import create_app
from app.saas.rate_limit import saas_rate_limiter
from app.scripts.seed_saas_from_legacy import (
    admin_update_tenant_plan,
    ensure_initial_admin_tenant,
)


@pytest.fixture(autouse=True)
def clean_saas_cutover_tables(monkeypatch: pytest.MonkeyPatch) -> None:
    test_fernet_key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "app_encryption_key", test_fernet_key)
    saas_rate_limiter.reset_fallback()
    with SessionLocal() as db:
        db.execute(
            text(
                """
                TRUNCATE TABLE
                    public.tenant_webhook_endpoints,
                    public.tenant_api_keys,
                    public.tenant_list_items,
                    public.tenant_lists,
                    public.tenant_shop_profiles,
                    public.tenant_live_search_logs,
                    public.credit_ledger,
                    public.tenant_password_reset_tokens,
                    public.tenant_user_sessions,
                    public.users,
                    public.tenants,
                    public.global_contacts,
                    public.global_search_cache,
                    public.global_shops
                CASCADE;
                """
            )
        )
        db.commit()


def _seed_sample_shop_with_contacts() -> uuid.UUID:
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        shop = GlobalShop(
            domain="rhein-neckar-roesterei.de",
            canonical_url="https://rhein-neckar-roesterei.de/",
            company_name="Rhein-Neckar Rösterei GmbH",
            legal_form="GmbH",
            country_code="DE",
            postal_code="67346",
            city="Speyer",
            shop_system="shopify",
            is_ecommerce_shop=True,
            tech_stack={"shop_system": "shopify", "shop_confidence": 0.95},
            fulfillment_signals={
                "fulfillment_status": "self_fulfilled",
                "estimated_monthly_orders": 1000,
                "monthly_order_range": "500_1500",
                "estimated_sku_count": 120,
                "estimated_sku_bucket": "small_26_250",
            },
            crawler_fetched_at=now,
            created_at=now,
            updated_at=now,
        )
        db.add(shop)
        db.flush()

        db.add(
            GlobalContact(
                shop_id=shop.id,
                dedup_key=compute_contact_dedup_key(
                    full_name="Clara Röster",
                    email="clara@rhein-neckar-roesterei.de",
                    role="Geschäftsführerin",
                ),
                full_name="Clara Röster",
                role="Geschäftsführerin",
                email="clara@rhein-neckar-roesterei.de",
                phone="+49 6232 778899",
                is_opted_out=False,
                created_at=now,
                updated_at=now,
            )
        )
        db.add(
            GlobalContact(
                shop_id=shop.id,
                dedup_key=compute_contact_dedup_key(
                    full_name="Opted Out",
                    email="widerspruch@rhein-neckar-roesterei.de",
                    role="Kontakt",
                ),
                full_name="Opted Out",
                role="Kontakt",
                email="widerspruch@rhein-neckar-roesterei.de",
                is_opted_out=True,
                opted_out_at=now,
                created_at=now,
                updated_at=now,
            )
        )
        db.commit()
        return shop.id


def test_system_admin_has_all_functions_available_even_on_free_tier_while_free_tenant_stays_gated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shop_id = _seed_sample_shop_with_contacts()

    with SessionLocal() as db:
        admin_tid, _, _, _, _ = ensure_initial_admin_tenant(
            db,
            admin_email="admin@weber-simon.de",
            admin_password="Admin-Secure-Password-2026!",
            plan_tier="free",
            initial_credits=0,
        )
        # Selbst mit plan_tier='free' und 0 Credits müssen für System-Admin alle Funktionen aktiv sein
        admin_update_tenant_plan(db, tenant_id=admin_tid, plan_tier="free")

    app = create_app()
    with (
        TestClient(app) as admin_client,
        TestClient(app) as free_client,
    ):
        # 1. Regulärer Free-Mandant registriert sich -> Kontakte maskiert (***) & Admin-API gesperrt
        reg_resp = free_client.post(
            "/api/v1/saas/auth/register",
            json={
                "email": "kunde@free-3pl.de",
                "password": "Free-Customer-Password-2026!",
                "full_name": "Free Kunde",
                "tenant_name": "Free 3PL Logistik",
            },
        )
        assert reg_resp.status_code == 201
        free_tid = uuid.UUID(reg_resp.json()["tenant_id"])

        free_shops = free_client.get("/api/v1/saas/shops").json()["items"]
        assert len(free_shops) == 1
        assert free_shops[0]["contacts_masked"] is True
        assert free_shops[0]["contacts"][0]["email"] == "***"
        assert free_client.get("/api/v1/saas/admin/tenants").status_code == 403

        # Auch direkt auf PostgreSQL-DB-Ebene blockiert admin_list_tenants_summary() Nicht-Admins!
        with SessionLocal() as db:
            with pytest.raises(ProgrammingError):
                admin_list_tenants_directory(db, acting_admin_tenant_id=free_tid)

        # 2. System-Admin loggt sich ein -> sofort Vollzugriff auf alle Funktionen
        login_resp = admin_client.post(
            "/api/v1/saas/auth/login",
            json={
                "email": "admin@weber-simon.de",
                "password": "Admin-Secure-Password-2026!",
            },
        )
        assert login_resp.status_code == 200
        assert login_resp.json()["is_system_admin"] is True

        # Admin sieht aktive Kontakte sofort unmaskiert, DSGVO-Opt-out bleibt strikt ausgeblendet
        admin_shops = admin_client.get("/api/v1/saas/shops").json()["items"]
        assert len(admin_shops) == 1
        s0 = admin_shops[0]
        assert s0["contacts_masked"] is False
        assert len(s0["contacts"]) == 1
        assert s0["contacts"][0]["email"] == "clara@rhein-neckar-roesterei.de"
        assert "estimated_monthly_revenue_eur" in s0["tenant_profile"]["icp_breakdown"]
        assert s0["tenant_profile"]["icp_breakdown"]["estimated_monthly_revenue_eur"] == 2530.0

        # Admin-Unlock kostet 0 Credits trotz 0 Guthaben
        unlock_resp = admin_client.post(f"/api/v1/saas/shops/{shop_id}/unlock")
        assert unlock_resp.status_code == 200
        assert unlock_resp.json()["credits_charged"] == 0

        # Admin CSV-Export aller gefilterten Shops (unlocked_only=false)
        csv_resp = admin_client.get(
            "/api/v1/saas/shops/export/csv",
            params={"unlocked_only": "false", "delimiter": ";"},
        )
        assert csv_resp.status_code == 200
        assert "clara@rhein-neckar-roesterei.de" in csv_resp.text
        assert "widerspruch@rhein-neckar-roesterei.de" not in csv_resp.text

        # Admin kann ICP-Gewichte & Preismodell speichern
        icp_cfg = admin_client.get("/api/v1/saas/icp-weights").json()
        icp_cfg["pick_pack_fee_eur"] = 3.0
        upd_icp = admin_client.put("/api/v1/saas/icp-weights", json=icp_cfg)
        assert upd_icp.status_code == 200

        # Admin Daten-Korrektur (Bestellungen & SKUs überschreiben + neu bewerten)
        qual_resp = admin_client.patch(
            f"/api/v1/saas/admin/shops/{shop_id}/qualification",
            json={
                "estimated_monthly_orders": 2000,
                "estimated_sku_count": 200,
                "fulfillment_status": "self_fulfilled",
            },
        )
        assert qual_resp.status_code == 200
        assert (
            qual_resp.json()["tenant_profile"]["icp_breakdown"]["estimated_monthly_revenue_eur"]
            == 6030.0
        )

        # Admin Kampagnen-Vorschau, Mandantenverzeichnis, Overview & Agency API-Keys
        prev_resp = admin_client.post(
            "/api/v1/saas/admin/campaigns/preview",
            json={
                "provider_code": "mock",
                "categories": ["Kaffee", "Tee"],
                "regions": ["Speyer"],
                "intents": ["Onlineshop"],
                "depth": 20,
            },
        )
        assert prev_resp.status_code == 200
        assert prev_resp.json()["queries_to_run"] == 2

        tenants_resp = admin_client.get("/api/v1/saas/admin/tenants")
        assert tenants_resp.status_code == 200
        assert len(tenants_resp.json()) == 2

        ov_resp = admin_client.get("/api/v1/saas/overview")
        assert ov_resp.status_code == 200
        assert ov_resp.json()["shops_total"] == 1

        ak_resp = admin_client.post("/api/v1/saas/api-keys", json={"name": "Admin CLI Key"})
        assert ak_resp.status_code == 201
        assert ak_resp.json()["plaintext_key"].startswith("fli_ak_")

        # System-Admin-Konto ist vor versehentlicher Eigenlöschung geschützt
        del_admin = admin_client.post(
            "/api/v1/saas/auth/delete-account",
            json={"current_password": "Admin-Secure-Password-2026!"},
        )
        assert del_admin.status_code == 400

        # 3. Legacy-Endpunkt-Schutz im SaaS-Prod-Modus: Blockiert Free-User, erlaubt System-Admin
        monkeypatch.setattr(settings, "legacy_api_admin_only", True)
        assert free_client.get("/api/v1/domains").status_code == 403
        assert admin_client.get("/api/v1/domains").status_code == 200


def test_saas_account_lifecycle_profile_sessions_and_password_reset() -> None:
    app = create_app()
    with TestClient(app) as client:
        reg = client.post(
            "/api/v1/saas/auth/register",
            json={
                "email": "user@lifecycle-test.de",
                "password": "Initial-Password-2026!",
                "full_name": "Max Beispiel",
                "tenant_name": "Beispiel Fulfillment",
            },
        )
        assert reg.status_code == 201

        upd = client.patch(
            "/api/v1/saas/auth/me",
            json={"full_name": "Maxime Beispiel", "tenant_name": "Beispiel 3PL GmbH"},
        )
        assert upd.status_code == 200
        assert upd.json()["tenant_name"] == "Beispiel 3PL GmbH"

        sessions = client.get("/api/v1/saas/auth/sessions").json()
        assert len(sessions) == 1
        assert sessions[0]["is_current"] is True

        # Forgot + Reset Password
        forgot = client.post(
            "/api/v1/saas/auth/forgot-password",
            json={"email": "user@lifecycle-test.de"},
        )
        assert forgot.status_code == 200
        dev_token = forgot.json()["dev_reset_token"]
        assert dev_token

        reset = client.post(
            "/api/v1/saas/auth/reset-password",
            json={"token": dev_token, "new_password": "Reset-New-Password-2026!"},
        )
        assert reset.status_code == 200

        # Alte Session wurde durch Passwort-Reset invalidiert
        assert client.get("/api/v1/saas/auth/me").status_code == 401

        relogin = client.post(
            "/api/v1/saas/auth/login",
            json={
                "email": "user@lifecycle-test.de",
                "password": "Reset-New-Password-2026!",
            },
        )
        assert relogin.status_code == 200
