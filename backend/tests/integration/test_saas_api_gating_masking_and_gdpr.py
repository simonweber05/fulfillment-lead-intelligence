from datetime import datetime, timezone
import uuid

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import text

from app.db.models.saas_models import (
    GlobalContact,
    GlobalShop,
    compute_contact_dedup_key,
)
from app.db.session import SessionLocal
from app.main import create_app
from app.saas.rate_limit import saas_rate_limiter
from app.scripts.seed_saas_from_legacy import ensure_initial_admin_tenant


@pytest.fixture(autouse=True)
def clean_saas_api_state() -> None:
    saas_rate_limiter.reset_fallback()
    with SessionLocal() as db:
        db.execute(
            text(
                """
                TRUNCATE TABLE
                    public.tenant_list_items,
                    public.tenant_lists,
                    public.tenant_shop_profiles,
                    public.tenant_live_search_logs,
                    public.credit_ledger,
                    public.tenant_password_reset_tokens,
                    public.tenant_user_sessions,
                    public.users,
                    public.tenants,
                    public.global_search_cache,
                    public.global_contacts,
                    public.global_shops
                RESTART IDENTITY CASCADE;
                """
            )
        )
        db.commit()


def _seed_two_shops_with_contacts() -> tuple[uuid.UUID, uuid.UUID]:
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        shop1 = GlobalShop(
            domain="tee-kult.de",
            canonical_url="https://tee-kult.de/",
            company_name="Tee Kult GmbH",
            legal_form="GmbH",
            vat_id="DE111222333",
            country_code="DE",
            postal_code="67346",
            city="Speyer",
            shop_system="shopify",
            is_ecommerce_shop=True,
            fulfillment_signals={
                "fulfillment_status": "self_fulfilled",
                "contact_phones": ["+49 6232 998877"],
            },
            crawler_fetched_at=now,
            created_at=now,
            updated_at=now,
        )
        shop2 = GlobalShop(
            domain="keramik-atelier.de",
            canonical_url="https://keramik-atelier.de/",
            company_name="Keramik Atelier UG",
            country_code="DE",
            shop_system="shopware",
            is_ecommerce_shop=True,
            crawler_fetched_at=now,
            created_at=now,
            updated_at=now,
        )
        db.add_all([shop1, shop2])
        db.flush()

        db.add_all(
            [
                GlobalContact(
                    shop_id=shop1.id,
                    dedup_key=compute_contact_dedup_key(
                        full_name="Clara Grün",
                        email="clara@tee-kult.de",
                    ),
                    full_name="Clara Grün",
                    role="Geschäftsführerin",
                    email="clara@tee-kult.de",
                    phone="+49 6232 998877",
                    linkedin_url="https://linkedin.com/in/clara-gruen",
                    is_opted_out=False,
                    verified_at=now,
                    created_at=now,
                    updated_at=now,
                ),
                GlobalContact(
                    shop_id=shop2.id,
                    dedup_key=compute_contact_dedup_key(
                        full_name="Jonas Ton",
                        email="jonas@keramik-atelier.de",
                    ),
                    full_name="Jonas Ton",
                    role="Inhaber",
                    email="jonas@keramik-atelier.de",
                    phone="+49 30 554433",
                    is_opted_out=False,
                    verified_at=now,
                    created_at=now,
                    updated_at=now,
                ),
            ]
        )
        db.commit()
        return shop1.id, shop2.id


def test_unauthenticated_requests_are_strictly_rejected() -> None:
    shop1_id, _ = _seed_two_shops_with_contacts()
    with TestClient(create_app()) as client:
        assert client.get("/api/v1/saas/auth/me").status_code == 401
        assert client.get("/api/v1/saas/shops").status_code == 401
        assert client.get(f"/api/v1/saas/shops/{shop1_id}").status_code == 401
        assert client.post(f"/api/v1/saas/shops/{shop1_id}/unlock").status_code == 401
        assert client.get("/api/v1/saas/shops/export/csv").status_code == 401
        assert client.get("/api/v1/saas/lists").status_code == 401
        assert client.get("/api/v1/saas/credits/ledger").status_code == 401


def test_free_plan_pii_masking_feature_gates_and_csrf_protection() -> None:
    shop1_id, _ = _seed_two_shops_with_contacts()
    app = create_app()

    with TestClient(app) as free_client:
        reg = free_client.post(
            "/api/v1/saas/auth/register",
            json={
                "email": "founder@free-3pl.de",
                "password": "SuperSecure-Free-2026!",
                "full_name": "Max Free",
                "tenant_name": "Free Logistics GmbH",
            },
        )
        assert reg.status_code == 201
        me = reg.json()
        assert me["plan_tier"] == "free"
        assert me["credit_balance"] == 0
        assert me["daily_live_search_limit"] == 3
        assert me["remaining_live_searches_24h"] == 3

        # 1. Suche funktioniert im Free-Plan, aber ALLE Kontaktdaten sind maskiert (***)
        shops_resp = free_client.get("/api/v1/saas/shops", params={"search": "tee-kult"})
        assert shops_resp.status_code == 200
        raw_text = shops_resp.text
        assert "Clara" not in raw_text
        assert "clara@tee-kult.de" not in raw_text
        assert "998877" not in raw_text
        assert "linkedin.com/in/clara-gruen" not in raw_text

        item = shops_resp.json()["items"][0]
        assert item["contacts_available_count"] == 1
        assert item["contacts_masked"] is True
        contact = item["contacts"][0]
        assert contact["full_name"] == "***"
        assert contact["email"] == "***"
        assert contact["phone"] == "***"
        assert contact["linkedin_url"] == "***"
        assert contact["role"] == "Geschäftsführerin"

        # 2. Listen funktionieren im Free-Plan, Kontakte bleiben darin maskiert
        created_list = free_client.post(
            "/api/v1/saas/lists",
            json={"name": "Interessante Tee-Shops"},
        )
        assert created_list.status_code == 201
        list_id = created_list.json()["id"]

        added = free_client.post(
            f"/api/v1/saas/lists/{list_id}/items",
            json={"shop_id": str(shop1_id)},
        )
        assert added.status_code == 200
        assert added.json()["shops"][0]["contacts"][0]["email"] == "***"

        # 3. Pro-/Agency- und Admin-Features sind im Free-Plan hart gesperrt (403)
        assert free_client.post(f"/api/v1/saas/shops/{shop1_id}/unlock").status_code == 403
        assert free_client.get("/api/v1/saas/shops/export/csv").status_code == 403
        assert free_client.put("/api/v1/saas/icp-weights", json={}).status_code == 403
        assert (
            free_client.patch(
                f"/api/v1/saas/shops/{shop1_id}/profile",
                json={"notes": "Notiz"},
            ).status_code
            == 403
        )
        assert (
            free_client.post(
                f"/api/v1/saas/admin/tenants/{me['tenant_id']}/credits",
                json={"amount": 100},
            ).status_code
            == 403
        )

        # 4. Cross-Origin Cookie-Schreibzugriff wird durch CSRF-Middleware blockiert
        csrf_resp = free_client.post(
            "/api/v1/saas/lists",
            json={"name": "Evil List"},
            headers={"Origin": "https://attacker.example.com"},
        )
        assert csrf_resp.status_code == 403


def test_pro_unlock_csv_export_tenant_isolation_and_global_gdpr_opt_out() -> None:
    shop1_id, shop2_id = _seed_two_shops_with_contacts()
    with SessionLocal() as db:
        ensure_initial_admin_tenant(
            db,
            admin_email="sysadmin@weber-simon.de",
            admin_password="SysAdmin-Strong-2026!",
            initial_credits=100,
        )
        db.commit()

    app = create_app()
    with (
        TestClient(app) as admin_client,
        TestClient(app) as tenant_a_client,
        TestClient(app) as tenant_b_client,
    ):
        # Registriere Mandant A und Mandant B
        reg_a = tenant_a_client.post(
            "/api/v1/saas/auth/register",
            json={
                "email": "alpha@3pl-a.de",
                "password": "Alpha-Secure-Password-1!",
                "full_name": "Alpha Owner",
                "tenant_name": "Alpha 3PL GmbH",
            },
        )
        assert reg_a.status_code == 201
        tenant_a_id = reg_a.json()["tenant_id"]

        reg_b = tenant_b_client.post(
            "/api/v1/saas/auth/register",
            json={
                "email": "beta@3pl-b.de",
                "password": "Beta-Secure-Password-1!",
                "full_name": "Beta Owner",
                "tenant_name": "Beta 3PL GmbH",
            },
        )
        assert reg_b.status_code == 201
        tenant_b_id = reg_b.json()["tenant_id"]

        # System-Admin loggt ein und hebt Mandant A & B auf Pro (+1 Credit für Mandant A)
        adm_login = admin_client.post(
            "/api/v1/saas/auth/login",
            json={
                "email": "sysadmin@weber-simon.de",
                "password": "SysAdmin-Strong-2026!",
            },
        )
        assert adm_login.status_code == 200

        assert (
            admin_client.patch(
                f"/api/v1/saas/admin/tenants/{tenant_a_id}/plan",
                json={"plan_tier": "pro"},
            ).status_code
            == 200
        )
        assert (
            admin_client.patch(
                f"/api/v1/saas/admin/tenants/{tenant_b_id}/plan",
                json={"plan_tier": "pro"},
            ).status_code
            == 200
        )
        grant_resp = admin_client.post(
            f"/api/v1/saas/admin/tenants/{tenant_a_id}/credits",
            json={"amount": 1, "reason": "manual_grant", "note": "Start-Credit"},
        )
        assert grant_resp.status_code == 200
        assert grant_resp.json()["new_balance"] == 1

        # Vor dem Unlock sind Kontakte auch im Pro-Plan maskiert!
        locked_detail = tenant_a_client.get(f"/api/v1/saas/shops/{shop1_id}")
        assert locked_detail.status_code == 200
        assert locked_detail.json()["contacts_masked"] is True
        assert locked_detail.json()["contacts"][0]["email"] == "***"

        # Mandant A schaltet Shop 1 frei (-1 Credit) -> Klartext sichtbar
        unlock1 = tenant_a_client.post(f"/api/v1/saas/shops/{shop1_id}/unlock")
        assert unlock1.status_code == 200
        u1_data = unlock1.json()
        assert u1_data["credits_charged"] == 1
        assert u1_data["remaining_credits"] == 0
        assert u1_data["shop"]["contacts_masked"] is False
        assert u1_data["shop"]["contacts"][0]["full_name"] == "Clara Grün"
        assert u1_data["shop"]["contacts"][0]["email"] == "clara@tee-kult.de"

        # Zweiter Shop-Unlock durch Mandant A bei 0 Credits -> 402 Payment Required
        unlock2 = tenant_a_client.post(f"/api/v1/saas/shops/{shop2_id}/unlock")
        assert unlock2.status_code == 402

        # Erneuter Abruf/Unlock auf Shop 1 bleibt dauerhaft kostenlos & unmaskiert
        unlock1_again = tenant_a_client.post(f"/api/v1/saas/shops/{shop1_id}/unlock")
        assert unlock1_again.status_code == 200
        assert unlock1_again.json()["already_unlocked"] is True
        assert unlock1_again.json()["credits_charged"] == 0

        # CSV-Export von Mandant A enthält NUR den freigeschalteten Shop 1, NICHT Shop 2!
        csv_a = tenant_a_client.get("/api/v1/saas/shops/export/csv")
        assert csv_a.status_code == 200
        assert "tee-kult.de" in csv_a.text
        assert "clara@tee-kult.de" in csv_a.text
        assert "keramik-atelier.de" not in csv_a.text
        assert "jonas@keramik-atelier.de" not in csv_a.text

        # Strikte Mandantentrennung: Für Pro-Mandant B ist Shop 1 weiterhin gesperrt & maskiert!
        detail_b = tenant_b_client.get(f"/api/v1/saas/shops/{shop1_id}")
        assert detail_b.status_code == 200
        assert detail_b.json()["contacts_masked"] is True
        assert detail_b.json()["contacts"][0]["email"] == "***"
        csv_b = tenant_b_client.get("/api/v1/saas/shops/export/csv")
        assert "tee-kult.de" not in csv_b.text

        # Globaler DSGVO-Widerspruch blendet Kontakt SOFORT auch für Mandant A aus (Detail + CSV)!
        opt_out = tenant_b_client.post(
            "/api/v1/saas/gdpr/opt-out",
            json={"email": "clara@tee-kult.de"},
        )
        assert opt_out.status_code == 200
        assert opt_out.json()["opted_out_contacts"] == 1

        after_opt_out_a = tenant_a_client.get(f"/api/v1/saas/shops/{shop1_id}")
        assert after_opt_out_a.status_code == 200
        assert after_opt_out_a.json()["contacts"] == []
        assert "clara@tee-kult.de" not in after_opt_out_a.text

        csv_after_opt_out = tenant_a_client.get("/api/v1/saas/shops/export/csv")
        assert "clara@tee-kult.de" not in csv_after_opt_out.text
        assert "Clara Grün" not in csv_after_opt_out.text
