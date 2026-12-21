import asyncio
from datetime import datetime, timezone
import hashlib
import hmac
import json
import time
import uuid

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import text

from app.core.config import settings
from app.db.models.saas_models import (
    GlobalContact,
    GlobalShop,
    Tenant,
    compute_contact_dedup_key,
)
from app.db.rls import rls_session
from app.db.session import SessionLocal
from app.main import create_app
from app.saas.agency_service import AgencyManagementService
from app.saas.billing_service import StripeBillingService
from app.saas.crypto import CIPHERTEXT_PREFIX, SecretDecryptionError, SecretVaultService
from app.saas.hubspot_service import TenantHubSpotService
from app.saas.rate_limit import saas_rate_limiter


@pytest.fixture(autouse=True)
def clean_phase4_state() -> None:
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
                    public.global_search_cache,
                    public.global_contacts,
                    public.global_shops
                RESTART IDENTITY CASCADE;
                """
            )
        )
        db.commit()


def _sign_stripe_payload(raw_body: bytes, secret: str, *, ts: int | None = None) -> str:
    epoch = ts if ts is not None else int(time.time())
    mac = hmac.new(
        secret.encode("utf-8"),
        f"{epoch}.".encode("ascii") + raw_body,
        hashlib.sha256,
    ).hexdigest()
    return f"t={epoch},v1={mac}"


def _seed_shop_with_active_and_opted_out_contacts() -> uuid.UUID:
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        shop = GlobalShop(
            domain="rhein-neckar-snacks.de",
            canonical_url="https://rhein-neckar-snacks.de/",
            company_name="Rhein-Neckar Snacks GmbH",
            legal_form="GmbH",
            vat_id="DE555666777",
            country_code="DE",
            postal_code="67346",
            city="Speyer",
            shop_system="shopify",
            is_ecommerce_shop=True,
            crawler_fetched_at=now,
            created_at=now,
            updated_at=now,
        )
        db.add(shop)
        db.flush()
        db.add_all(
            [
                GlobalContact(
                    shop_id=shop.id,
                    dedup_key=compute_contact_dedup_key(
                        full_name="Moritz Aktiv",
                        email="moritz@rhein-neckar-snacks.de",
                    ),
                    full_name="Moritz Aktiv",
                    role="Geschäftsführer",
                    email="moritz@rhein-neckar-snacks.de",
                    phone="+49 6232 111222",
                    is_opted_out=False,
                    created_at=now,
                    updated_at=now,
                ),
                GlobalContact(
                    shop_id=shop.id,
                    dedup_key=compute_contact_dedup_key(
                        full_name="Gesperrt DSGVO",
                        email="gesperrt@rhein-neckar-snacks.de",
                    ),
                    full_name="Gesperrt DSGVO",
                    role="Prokurist",
                    email="gesperrt@rhein-neckar-snacks.de",
                    is_opted_out=True,
                    opted_out_at=now,
                    created_at=now,
                    updated_at=now,
                ),
            ]
        )
        db.commit()
        return shop.id


def test_secret_vault_encryption_and_key_rotation() -> None:
    vault_old = SecretVaultService("old-master-key-2025")
    ct = vault_old.encrypt_secret("pat-eu1-super-secret-hubspot-token")
    assert ct.startswith(CIPHERTEXT_PREFIX)
    assert "super-secret" not in ct

    # MultiFernet Rotation: neuer Key vorne, alter Key dahinter -> entschlüsselt weiter
    vault_rotated = SecretVaultService("new-master-key-2026,old-master-key-2025")
    assert vault_rotated.decrypt_secret(ct) == "pat-eu1-super-secret-hubspot-token"

    # Falscher Key schlägt fehl
    vault_wrong = SecretVaultService("completely-different-key")
    with pytest.raises(SecretDecryptionError):
        vault_wrong.decrypt_secret(ct)


def test_stripe_webhooks_upgrade_allowance_topup_idempotency_and_downgrade(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wh_secret = "whsec_test_stripe_phase4_secret"
    monkeypatch.setattr(settings, "stripe_webhook_secret", wh_secret)
    monkeypatch.setattr(settings, "stripe_secret_key", "sk_test_mock_123")
    monkeypatch.setattr(settings, "stripe_price_agency_monthly", "price_agency_m")
    monkeypatch.setattr(settings, "stripe_price_credits_100", "price_topup_100")
    monkeypatch.setattr(settings, "stripe_agency_monthly_credits", 500)

    app = create_app()
    with TestClient(app) as client:
        reg = client.post(
            "/api/v1/saas/auth/register",
            json={
                "email": "billing@agency-3pl.de",
                "password": "Billing-Strong-Password-2026!",
                "full_name": "Billing Owner",
                "tenant_name": "Agency Fulfillment GmbH",
            },
        )
        assert reg.status_code == 201
        tenant_id = reg.json()["tenant_id"]

        # 1. Ungültige Signatur & abgelaufener Replay-Zeitstempel werden abgelehnt (400)
        dummy_body = json.dumps({"id": "evt_bad", "type": "invoice.paid"}).encode("utf-8")
        bad_resp = client.post(
            "/api/v1/saas/billing/webhooks/stripe",
            content=dummy_body,
            headers={"Stripe-Signature": "t=1700000000,v1=deadbeef"},
        )
        assert bad_resp.status_code == 400

        expired_sig = _sign_stripe_payload(
            dummy_body,
            wh_secret,
            ts=int(time.time()) - 900,
        )
        expired_resp = client.post(
            "/api/v1/saas/billing/webhooks/stripe",
            content=dummy_body,
            headers={"Stripe-Signature": expired_sig},
        )
        assert expired_resp.status_code == 400

        # 2. checkout.session.completed (Subscription -> Upgrade auf 'agency')
        sub_checkout_body = json.dumps(
            {
                "id": "evt_cs_sub_1",
                "type": "checkout.session.completed",
                "data": {
                    "object": {
                        "id": "cs_live_sub_001",
                        "mode": "subscription",
                        "customer": "cus_agency_001",
                        "subscription": "sub_agency_001",
                        "client_reference_id": tenant_id,
                        "metadata": {
                            "tenant_id": tenant_id,
                            "checkout_kind": "subscription",
                            "target_plan": "agency",
                        },
                    }
                },
            }
        ).encode("utf-8")
        r_sub = client.post(
            "/api/v1/saas/billing/webhooks/stripe",
            content=sub_checkout_body,
            headers={"Stripe-Signature": _sign_stripe_payload(sub_checkout_body, wh_secret)},
        )
        assert r_sub.status_code == 200
        assert r_sub.json()["updated_plan_tier"] == "agency"

        # 3. invoice.paid (über stripe_customer_id aufgelöst!) -> +500 monthly_allowance Credits (idempotent!)
        inv_body = json.dumps(
            {
                "id": "evt_inv_1",
                "type": "invoice.paid",
                "data": {
                    "object": {
                        "id": "in_agency_month_1",
                        "customer": "cus_agency_001",
                        "subscription": "sub_agency_001",
                        "lines": {
                            "data": [{"price": {"id": "price_agency_m"}}]
                        },
                    }
                },
            }
        ).encode("utf-8")
        r_inv1 = client.post(
            "/api/v1/saas/billing/webhooks/stripe",
            content=inv_body,
            headers={"Stripe-Signature": _sign_stripe_payload(inv_body, wh_secret)},
        )
        assert r_inv1.status_code == 200
        assert r_inv1.json()["credits_granted"] == 500

        # Webhook-Replay derselben Invoice -> 0 doppelte Credits!
        r_inv2 = client.post(
            "/api/v1/saas/billing/webhooks/stripe",
            content=inv_body,
            headers={"Stripe-Signature": _sign_stripe_payload(inv_body, wh_secret)},
        )
        assert r_inv2.status_code == 200
        assert r_inv2.json()["credits_granted"] == 0

        # 4. Einmaliges Top-up (+150 Credits -> Saldo 650)
        topup_body = json.dumps(
            {
                "id": "evt_cs_topup_1",
                "type": "checkout.session.completed",
                "data": {
                    "object": {
                        "id": "cs_live_topup_150",
                        "mode": "payment",
                        "customer": "cus_agency_001",
                        "metadata": {
                            "tenant_id": tenant_id,
                            "checkout_kind": "topup",
                            "credits_amount": "150",
                        },
                    }
                },
            }
        ).encode("utf-8")
        r_top = client.post(
            "/api/v1/saas/billing/webhooks/stripe",
            content=topup_body,
            headers={"Stripe-Signature": _sign_stripe_payload(topup_body, wh_secret)},
        )
        assert r_top.status_code == 200
        assert r_top.json()["credits_granted"] == 150

        me_agency = client.get("/api/v1/saas/auth/me").json()
        assert me_agency["plan_tier"] == "agency"
        assert me_agency["credit_balance"] == 650
        assert me_agency["daily_live_search_limit"] == 1000

        # 5. Mocked Stripe Checkout & Billing Portal API-Erzeugung testen
        def _stripe_api_handler(req: httpx.Request) -> httpx.Response:
            if req.url.path == "/v1/checkout/sessions":
                return httpx.Response(
                    200,
                    json={
                        "id": "cs_created_99",
                        "url": "https://checkout.stripe.com/c/pay/cs_created_99",
                    },
                )
            return httpx.Response(
                200,
                json={"url": "https://billing.stripe.com/p/session/test_portal"},
            )

        with SessionLocal() as db:
            billing_svc = StripeBillingService(
                db,
                transport=httpx.MockTransport(_stripe_api_handler),
            )
            co = asyncio.run(
                billing_svc.create_checkout_session(
                    tenant_id=uuid.UUID(tenant_id),
                    user_role="owner",
                    user_email="billing@agency-3pl.de",
                    checkout_kind="topup",
                    credits_amount=100,
                    success_url="https://app.example/ok",
                    cancel_url="https://app.example/cancel",
                )
            )
            assert co.session_id == "cs_created_99"
            portal = asyncio.run(
                billing_svc.create_billing_portal_session(
                    tenant_id=uuid.UUID(tenant_id),
                    user_role="owner",
                    return_url="https://app.example/dashboard",
                )
            )
            assert "billing.stripe.com" in portal.portal_url

        # 6. Abo-Kündigung -> Downgrade auf 'free', gekaufte Credits bleiben erhalten
        del_body = json.dumps(
            {
                "id": "evt_sub_del_1",
                "type": "customer.subscription.deleted",
                "data": {
                    "object": {
                        "id": "sub_agency_001",
                        "customer": "cus_agency_001",
                        "status": "canceled",
                    }
                },
            }
        ).encode("utf-8")
        r_del = client.post(
            "/api/v1/saas/billing/webhooks/stripe",
            content=del_body,
            headers={"Stripe-Signature": _sign_stripe_payload(del_body, wh_secret)},
        )
        assert r_del.status_code == 200
        assert r_del.json()["updated_plan_tier"] == "free"
        me_after = client.get("/api/v1/saas/auth/me").json()
        assert me_after["plan_tier"] == "free"
        assert me_after["credit_balance"] == 650
        assert me_after["daily_live_search_limit"] == 3


def test_agency_encrypted_hubspot_sync_team_seats_api_keys_and_webhooks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shop_id = _seed_shop_with_active_and_opted_out_contacts()
    wh_secret = "whsec_agency_flow"
    monkeypatch.setattr(settings, "stripe_webhook_secret", wh_secret)

    app = create_app()
    with (
        TestClient(app) as owner_client,
        TestClient(app) as member_client,
        TestClient(app) as api_key_client,
    ):
        reg = owner_client.post(
            "/api/v1/saas/auth/register",
            json={
                "email": "ceo@scale-3pl.de",
                "password": "Scale-Owner-Password-2026!",
                "full_name": "Scale Owner",
                "tenant_name": "Scale 3PL Agency",
            },
        )
        assert reg.status_code == 201
        tenant_id = uuid.UUID(reg.json()["tenant_id"])

        # Im Free-Plan sind Agency-Endpunkte gesperrt (403)
        assert owner_client.get("/api/v1/saas/integrations/hubspot").status_code == 403
        assert owner_client.get("/api/v1/saas/team/members").status_code == 403
        assert owner_client.get("/api/v1/saas/api-keys").status_code == 403
        assert owner_client.get("/api/v1/saas/webhooks").status_code == 403

        # Upgrade auf Agency + 10 Credits via signiertem Stripe-Webhook
        upgrade_payload = json.dumps(
            {
                "id": "evt_up_agency",
                "type": "checkout.session.completed",
                "data": {
                    "object": {
                        "id": "cs_up_agency",
                        "mode": "subscription",
                        "customer": "cus_scale_1",
                        "subscription": "sub_scale_1",
                        "metadata": {"tenant_id": str(tenant_id), "target_plan": "agency"},
                    }
                },
            }
        ).encode("utf-8")
        owner_client.post(
            "/api/v1/saas/billing/webhooks/stripe",
            content=upgrade_payload,
            headers={"Stripe-Signature": _sign_stripe_payload(upgrade_payload, wh_secret)},
        )
        topup_payload = json.dumps(
            {
                "id": "evt_top_10",
                "type": "checkout.session.completed",
                "data": {
                    "object": {
                        "id": "cs_top_10",
                        "mode": "payment",
                        "customer": "cus_scale_1",
                        "metadata": {
                            "tenant_id": str(tenant_id),
                            "checkout_kind": "topup",
                            "credits_amount": "10",
                        },
                    }
                },
            }
        ).encode("utf-8")
        owner_client.post(
            "/api/v1/saas/billing/webhooks/stripe",
            content=topup_payload,
            headers={"Stripe-Signature": _sign_stripe_payload(topup_payload, wh_secret)},
        )

        # 1. HubSpot-Token hinterlegen -> in DB verschlüsselt (enc:v1:...), in API maskiert
        raw_hs_token = "pat-eu1-agency-live-token-9999"
        hs_put = owner_client.put(
            "/api/v1/saas/integrations/hubspot",
            json={"access_token": raw_hs_token},
        )
        assert hs_put.status_code == 200
        assert hs_put.json()["is_connected"] is True
        assert hs_put.json()["masked_token"] == "pat-eu••••9999"

        with rls_session(tenant_id) as db:
            t_row = db.get(Tenant, tenant_id)
            assert t_row is not None
            assert t_row.hubspot_token_encrypted is not None
            assert t_row.hubspot_token_encrypted.startswith(CIPHERTEXT_PREFIX)
            assert raw_hs_token not in t_row.hubspot_token_encrypted

        # 2. Nicht-freigeschalteter Shop darf NICHT zu HubSpot synchronisiert werden (409)
        assert (
            owner_client.post(f"/api/v1/saas/shops/{shop_id}/sync-hubspot").status_code
            == 409
        )

        # Shop freischalten (-1 Credit) -> danach HubSpot-Sync mit Mock-Transport ausführen
        assert owner_client.post(f"/api/v1/saas/shops/{shop_id}/unlock").status_code == 200

        sent_hubspot_bodies: list[dict] = []

        def _hubspot_mock(req: httpx.Request) -> httpx.Response:
            assert req.headers["Authorization"] == f"Bearer {raw_hs_token}"
            body = json.loads(req.content.decode("utf-8"))
            sent_hubspot_bodies.append(body)
            if req.url.path.endswith("/search"):
                return httpx.Response(200, json={"results": []})
            return httpx.Response(201, json={"id": "hs-comp-4242"})

        with SessionLocal() as db:
            hs_svc = TenantHubSpotService(
                db,
                transport=httpx.MockTransport(_hubspot_mock),
            )
            sync_res = asyncio.run(
                hs_svc.sync_unlocked_shop(tenant_id=tenant_id, shop_id=shop_id)
            )
            assert sync_res.sync_status == "synced"
            assert sync_res.hubspot_company_id == "hs-comp-4242"
            assert sync_res.action == "created"

        # Prüfe DSGVO-Schutz im HubSpot-Payload: aktiver Kontakt enthalten, Opt-out-Kontakt NICHT enthalten!
        created_props = sent_hubspot_bodies[-1]["properties"]
        assert "Moritz Aktiv" in created_props["description"]
        assert "gesperrt@rhein-neckar-snacks.de" not in json.dumps(created_props)
        assert "Gesperrt DSGVO" not in json.dumps(created_props)

        shop_detail = owner_client.get(f"/api/v1/saas/shops/{shop_id}").json()
        assert shop_detail["tenant_profile"]["hubspot_company_id"] == "hs-comp-4242"
        assert shop_detail["tenant_profile"]["hubspot_sync_status"] == "synced"

        # 3. Team-Seats: Owner lädt Member ein -> Member teilt Mandanten-Pool, darf aber keine Owner-Settings ändern
        add_mem = owner_client.post(
            "/api/v1/saas/team/members",
            json={
                "email": "sdr@scale-3pl.de",
                "full_name": "SDR Member",
                "password": "SDR-Member-Password-2026!",
                "role": "member",
            },
        )
        assert add_mem.status_code == 201
        member_id = add_mem.json()["id"]

        mem_login = member_client.post(
            "/api/v1/saas/auth/login",
            json={"email": "sdr@scale-3pl.de", "password": "SDR-Member-Password-2026!"},
        )
        assert mem_login.status_code == 200
        assert mem_login.json()["tenant_id"] == str(tenant_id)
        assert mem_login.json()["role"] == "member"

        # Member sieht den vom Owner freigeschalteten Shop unmaskiert
        mem_shop = member_client.get(f"/api/v1/saas/shops/{shop_id}").json()
        assert mem_shop["contacts_masked"] is False
        assert mem_shop["contacts"][0]["email"] == "moritz@rhein-neckar-snacks.de"

        # Member darf aber weder HubSpot trennen noch API-Keys anlegen noch Team-Mitglieder löschen (403)
        assert member_client.delete("/api/v1/saas/integrations/hubspot").status_code == 403
        assert (
            member_client.post("/api/v1/saas/api-keys", json={"name": "Nope"}).status_code
            == 403
        )
        assert (
            member_client.delete(f"/api/v1/saas/team/members/{member_id}").status_code
            == 403
        )

        # 4. Agency API-Key ('Bearer fli_ak_...') funktioniert ohne Cookie & wird bei Revoke sofort ungültig
        created_key = owner_client.post(
            "/api/v1/saas/api-keys",
            json={"name": "CRM Automation Key"},
        )
        assert created_key.status_code == 201
        raw_api_key = created_key.json()["plaintext_key"]
        key_id = created_key.json()["api_key"]["id"]
        assert raw_api_key.startswith("fli_ak_")

        ak_me = api_key_client.get(
            "/api/v1/saas/auth/me",
            headers={"Authorization": f"Bearer {raw_api_key}"},
        )
        assert ak_me.status_code == 200
        assert ak_me.json()["tenant_id"] == str(tenant_id)

        assert owner_client.delete(f"/api/v1/saas/api-keys/{key_id}").status_code == 204
        ak_after_revoke = api_key_client.get(
            "/api/v1/saas/auth/me",
            headers={"Authorization": f"Bearer {raw_api_key}"},
        )
        assert ak_after_revoke.status_code == 401

        # 5. Outbound-Webhooks: SSRF-Blockade für localhost/private IPs + HMAC-signierte Zustellung
        ssrf_attempt = owner_client.post(
            "/api/v1/saas/webhooks",
            json={
                "target_url": "http://127.0.0.1:9000/internal",
                "events": ["lead.unlocked"],
            },
        )
        assert ssrf_attempt.status_code == 422

        received_webhooks: list[tuple[bytes, dict[str, str]]] = []

        def _webhook_receiver(req: httpx.Request) -> httpx.Response:
            received_webhooks.append((req.content, dict(req.headers)))
            return httpx.Response(200, json={"ok": True})

        with SessionLocal() as db:
            agency_svc = AgencyManagementService(
                db,
                ip_resolver=lambda _host: ["93.184.216.34"],
                transport=httpx.MockTransport(_webhook_receiver),
            )
            created_wh = agency_svc.create_webhook_endpoint(
                tenant_id=tenant_id,
                acting_role="owner",
                target_url="https://hooks.partner-agency.example/fli",
                events=["lead.unlocked", "lead.hubspot_synced"],
            )
            delivered = asyncio.run(
                agency_svc.deliver_webhook(
                    tenant_id=tenant_id,
                    webhook_id=created_wh.endpoint.id,
                    event_type="lead.unlocked",
                    event_data={"shop_id": str(shop_id), "domain": "rhein-neckar-snacks.de"},
                )
            )
            assert delivered is True

        assert len(received_webhooks) == 1
        raw_wh_body, wh_headers = received_webhooks[0]
        assert wh_headers["x-fli-event"] == "lead.unlocked"
        sig_parts = dict(p.split("=", 1) for p in wh_headers["x-fli-signature"].split(","))
        expected_wh_mac = hmac.new(
            created_wh.plaintext_signing_secret.encode("utf-8"),
            f"{sig_parts['t']}.".encode("ascii") + raw_wh_body,
            hashlib.sha256,
        ).hexdigest()
        assert hmac.compare_digest(expected_wh_mac, sig_parts["v1"])
