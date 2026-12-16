from datetime import datetime, timezone
from decimal import Decimal
import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.auth.security import hash_password
from app.db.models.extraction_models import EntityProfile
from app.db.models.registry_models import Domain, WebEntity
from app.db.models.saas_models import (
    CreditLedgerEntry,
    GlobalContact,
    GlobalShop,
    Tenant,
    TenantList,
    TenantListItem,
    TenantShopProfile,
    TenantUser,
    compute_contact_dedup_key,
)
from app.db.rls import resolve_auth_target_by_email, rls_session
from app.db.session import SessionLocal
from app.scripts.seed_saas_from_legacy import (
    admin_grant_tenant_credits,
    admin_update_tenant_plan,
    seed_saas_from_legacy,
)


@pytest.fixture(autouse=True)
def clean_saas_and_legacy_tables() -> None:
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
                    public.global_shops,
                    intelligence.entity_profiles,
                    registry.web_entities,
                    registry.domains
                RESTART IDENTITY CASCADE;
                """
            )
        )
        db.commit()


def _create_tenant_with_owner(
    *,
    name: str,
    email: str,
    plan_tier: str = "pro",
) -> tuple[uuid.UUID, uuid.UUID]:
    tid = uuid.uuid4()
    uid = uuid.uuid4()
    now = datetime.now(timezone.utc)
    with rls_session(tid) as db:
        db.add(Tenant(id=tid, name=name, plan_tier=plan_tier, created_at=now, updated_at=now))
        db.flush()
        db.add(
            TenantUser(
                id=uid,
                tenant_id=tid,
                email=email,
                full_name=name,
                password_hash=hash_password("ValidPass-2026!"),
                role="owner",
                created_at=now,
                updated_at=now,
            )
        )
        db.commit()
    return tid, uid


def test_rls_fail_closed_and_strict_cross_tenant_isolation() -> None:
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        shop = GlobalShop(
            domain="kaffee-roesterei.de",
            canonical_url="https://kaffee-roesterei.de/",
            company_name="Kaffee Rösterei GmbH",
            country_code="DE",
            shop_system="shopify",
            is_ecommerce_shop=True,
            created_at=now,
            updated_at=now,
        )
        db.add(shop)
        db.commit()
        shop_id = shop.id

    tenant_a, _ = _create_tenant_with_owner(name="3PL Alpha", email="owner@alpha-3pl.de")
    tenant_b, _ = _create_tenant_with_owner(name="3PL Beta", email="owner@beta-3pl.de")

    with rls_session(tenant_a) as db_a:
        prof_a = TenantShopProfile(
            tenant_id=tenant_a,
            shop_id=shop_id,
            icp_score=Decimal("88.50"),
            is_unlocked=True,
            notes="Top-Kandidat für Lager Speyer",
        )
        list_a = TenantList(tenant_id=tenant_a, name="Q1 Outbound")
        db_a.add_all([prof_a, list_a])
        db_a.flush()
        db_a.add(TenantListItem(list_id=list_a.id, profile_id=prof_a.id))
        db_a.add(CreditLedgerEntry(tenant_id=tenant_a, amount=50, reason="manual_grant"))
        db_a.commit()
        prof_a_id = prof_a.id
        list_a_id = list_a.id

    # 1. Fail-Closed ohne gesetzten Tenant-Kontext (0 Zeilen sichtbar, Auth-Resolver funktioniert)
    with rls_session(None) as db_anon:
        assert db_anon.execute(select(Tenant)).scalars().all() == []
        assert db_anon.execute(select(TenantUser)).scalars().all() == []
        assert db_anon.execute(select(TenantShopProfile)).scalars().all() == []
        assert db_anon.execute(select(TenantList)).scalars().all() == []
        assert db_anon.execute(select(TenantListItem)).scalars().all() == []
        assert db_anon.execute(select(CreditLedgerEntry)).scalars().all() == []

        resolved = resolve_auth_target_by_email(db_anon, "OWNER@alpha-3pl.de")
        assert resolved is not None
        assert resolved.tenant_id == tenant_a

    # 2. Mandant B sieht nichts von Mandant A und darf weder fremde Zeilen schreiben noch fremde Profile verlinken
    with rls_session(tenant_b) as db_b:
        visible_tenants = db_b.execute(select(Tenant)).scalars().all()
        assert [t.id for t in visible_tenants] == [tenant_b]
        assert db_b.execute(select(TenantShopProfile)).scalars().all() == []
        assert db_b.execute(select(TenantList)).scalars().all() == []
        assert db_b.execute(select(CreditLedgerEntry)).scalars().all() == []

        list_b = TenantList(tenant_id=tenant_b, name="Beta Liste")
        db_b.add(list_b)
        db_b.commit()
        db_b.refresh(list_b)

        # Versuch, Profil A in Liste B einzuhängen -> RLS WITH CHECK blockiert!
        db_b.add(TenantListItem(list_id=list_b.id, profile_id=prof_a_id))
        with pytest.raises(DBAPIError):
            db_b.commit()
        db_b.rollback()

        # Versuch, unter Kontext B eine Zeile mit tenant_id=tenant_a anzulegen -> RLS blockiert!
        db_b.add(TenantList(tenant_id=tenant_a, name="Spoofed List"))
        with pytest.raises(DBAPIError):
            db_b.commit()
        db_b.rollback()

    # Mandant A hat weiterhin vollen Zugriff auf seine eigenen Daten
    with rls_session(tenant_a) as db_a:
        assert db_a.get(TenantList, list_a_id) is not None
        assert db_a.get(TenantShopProfile, prof_a_id) is not None


def test_credit_ledger_append_only_balance_trigger_and_idempotency() -> None:
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        shop = GlobalShop(domain="sport-outlet.de", created_at=now, updated_at=now)
        db.add(shop)
        db.commit()
        shop_id = shop.id

    tenant_id, _ = _create_tenant_with_owner(name="Credit Test GmbH", email="cfo@credit-test.de")

    with rls_session(tenant_id) as db:
        # Stripe Top-up (+5 Credits)
        entry = CreditLedgerEntry(
            tenant_id=tenant_id,
            amount=5,
            reason="stripe_topup",
            external_payment_id="pi_stripe_001",
        )
        db.add(entry)
        db.commit()
        entry_id = entry.id

        tenant = db.get(Tenant, tenant_id)
        assert tenant is not None
        assert tenant.credit_balance == 5

        # Gleiche Stripe-Payment-ID ein zweites Mal -> Unique Index verhindert Doppelgutschrift
        db.add(
            CreditLedgerEntry(
                tenant_id=tenant_id,
                amount=5,
                reason="stripe_topup",
                external_payment_id="pi_stripe_001",
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # Shop freischalten (-1 Credit) -> Saldo sinkt atomar auf 4
        db.add(
            CreditLedgerEntry(
                tenant_id=tenant_id,
                amount=-1,
                reason="unlock_shop",
                reference_shop_id=shop_id,
            )
        )
        db.commit()
        db.refresh(tenant)
        assert tenant.credit_balance == 4

        # Zweite Abbuchung für denselben Shop -> DB verhindert Doppelabbuchung
        db.add(
            CreditLedgerEntry(
                tenant_id=tenant_id,
                amount=-1,
                reason="unlock_shop",
                reference_shop_id=shop_id,
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # Überziehung (-10 bei Saldo 4) -> CHECK (credit_balance >= 0) bricht Transaktion ab
        db.add(
            CreditLedgerEntry(
                tenant_id=tenant_id,
                amount=-10,
                reason="admin_adjustment",
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # Append-only Schutz: UPDATE und direktes DELETE auf credit_ledger sind verboten
        with pytest.raises(DBAPIError):
            db.execute(
                text("UPDATE public.credit_ledger SET amount = 999 WHERE id = :id"),
                {"id": entry_id},
            )
        db.rollback()

        with pytest.raises(DBAPIError):
            db.execute(
                text("DELETE FROM public.credit_ledger WHERE id = :id"),
                {"id": entry_id},
            )
        db.rollback()


def test_dsgvo_opt_out_hides_contact_globally_in_active_view() -> None:
    now = datetime.now(timezone.utc)
    with rls_session(None) as db:
        shop = GlobalShop(domain="modehaus-nord.de", created_at=now, updated_at=now)
        db.add(shop)
        db.flush()

        visible_contact = GlobalContact(
            shop_id=shop.id,
            dedup_key=compute_contact_dedup_key(
                full_name="Anna Beispiel",
                email="anna@modehaus-nord.de",
            ),
            full_name="Anna Beispiel",
            role="Geschäftsführerin",
            email="anna@modehaus-nord.de",
            is_opted_out=False,
        )
        opted_out_contact = GlobalContact(
            shop_id=shop.id,
            dedup_key=compute_contact_dedup_key(
                full_name="Peter Widerspruch",
                email="peter@modehaus-nord.de",
            ),
            full_name="Peter Widerspruch",
            role="Inhaber",
            email="peter@modehaus-nord.de",
            is_opted_out=True,
            opted_out_at=now,
        )
        db.add_all([visible_contact, opted_out_contact])
        db.commit()

        active_emails = (
            db.execute(
                text("SELECT email FROM public.v_active_global_contacts WHERE shop_id = :sid"),
                {"sid": shop.id},
            )
            .scalars()
            .all()
        )
        assert active_emails == ["anna@modehaus-nord.de"]


def test_seed_saas_from_legacy_normalizes_domains_and_is_idempotent() -> None:
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        # 1. Standard-Shop mit Profil & Kontakten
        dom1 = Domain(
            registrable_domain="bio-tee-manufaktur.de",
            ascii_domain="bio-tee-manufaktur.de",
            top_level_domain="de",
            country_code="DE",
            canonical_host="www.bio-tee-manufaktur.de",
            canonical_url="https://www.bio-tee-manufaktur.de/",
            lifecycle_status="active",
            analysis_status="completed",
            is_shop=True,
            first_seen_at=now,
            last_seen_at=now,
            discovery_count=1,
            analysis_count=1,
            priority=50,
            created_at=now,
            updated_at=now,
        )
        # 2. Zwei getrennte Shopify-Subdomains unter myshopify.com (dürfen nicht kollidieren!)
        dom_shopify = Domain(
            registrable_domain="myshopify.com",
            ascii_domain="myshopify.com",
            top_level_domain="com",
            lifecycle_status="active",
            analysis_status="not_analyzed",
            first_seen_at=now,
            last_seen_at=now,
            discovery_count=2,
            analysis_count=0,
            priority=50,
            created_at=now,
            updated_at=now,
        )
        # 3. Ausgeschlossene Domain (muss übersprungen werden)
        dom_excluded = Domain(
            registrable_domain="blocked-portal.de",
            ascii_domain="blocked-portal.de",
            top_level_domain="de",
            lifecycle_status="excluded",
            analysis_status="not_analyzed",
            excluded_at=now,
            exclusion_reason="manual_block",
            first_seen_at=now,
            last_seen_at=now,
            discovery_count=1,
            analysis_count=0,
            priority=10,
            created_at=now,
            updated_at=now,
        )
        db.add_all([dom1, dom_shopify, dom_excluded])
        db.flush()

        ent1 = WebEntity(
            domain_id=dom1.id,
            entity_key="bio-tee-manufaktur.de",
            canonical_host="www.bio-tee-manufaktur.de",
            entity_type="standalone_site",
            canonical_url="https://www.bio-tee-manufaktur.de/",
            first_seen_at=now,
            last_seen_at=now,
            discovery_count=1,
        )
        ent_s1 = WebEntity(
            domain_id=dom_shopify.id,
            entity_key="brand-one.myshopify.com",
            canonical_host="brand-one.myshopify.com",
            entity_type="hosted_shop",
            platform="shopify",
            platform_tenant_id="brand-one",
            canonical_url="https://brand-one.myshopify.com/",
            first_seen_at=now,
            last_seen_at=now,
            discovery_count=1,
        )
        ent_s2 = WebEntity(
            domain_id=dom_shopify.id,
            entity_key="brand-two.myshopify.com",
            canonical_host="brand-two.myshopify.com",
            entity_type="hosted_shop",
            platform="shopify",
            platform_tenant_id="brand-two",
            canonical_url="https://brand-two.myshopify.com/",
            first_seen_at=now,
            last_seen_at=now,
            discovery_count=1,
        )
        db.add_all([ent1, ent_s1, ent_s2])
        db.flush()

        db.add(
            EntityProfile(
                domain_id=dom1.id,
                web_entity_id=ent1.id,
                is_ecommerce_shop=True,
                shop_confidence=Decimal("0.950"),
                detected_platform="shopware",
                platform_confidence=Decimal("0.920"),
                is_german_relevant=True,
                legal_name="Bio Tee Manufaktur GmbH",
                legal_form="GmbH",
                vat_id="DE123456789",
                postal_code="67346",
                city="Speyer",
                country_code="DE",
                contact_emails=["info@bio-tee-manufaktur.de"],
                contact_phones=["+49 6232 12345"],
                decision_makers=[{"name": "Clara Grün", "role": "Geschäftsführerin"}],
                shipping_carriers=["DHL", "DPD"],
                fulfillment_status="self_fulfilled",
                estimated_sku_count=140,
                estimated_monthly_orders=900,
                extracted_at=now,
                created_at=now,
                updated_at=now,
            )
        )
        db.commit()

        # Erster Seed-Lauf
        summary1 = seed_saas_from_legacy(
            db,
            admin_email="admin@weber-simon.de",
            admin_password="StrongAdminPassword-2026!",
            admin_full_name="Simon Weber",
            admin_tenant_name="Weber-Simon Fulfillment",
            plan_tier="agency",
            initial_credits=250,
        )
        assert summary1.legacy_tables_found is True
        assert summary1.shops_created == 3
        assert summary1.shops_skipped == 1
        assert summary1.contacts_created == 2
        assert summary1.admin_tenant_created is True
        assert summary1.admin_credit_balance == 250

        # Zweiter Seed-Lauf (idempotent -> 0 neue Shops, 0 doppelte Kontakte, keine doppelten Credits)
        summary2 = seed_saas_from_legacy(
            db,
            admin_email="admin@weber-simon.de",
            admin_password="StrongAdminPassword-2026!",
            initial_credits=250,
        )
        assert summary2.shops_created == 0
        assert summary2.shops_updated == 3
        assert summary2.contacts_created == 0
        assert summary2.admin_tenant_created is False
        assert summary2.admin_credit_balance == 250

        # Admin-Hilfsfunktionen für Plan- & Credit-Vergabe prüfen
        new_balance = admin_grant_tenant_credits(
            db,
            tenant_id=summary1.admin_tenant_id,
            amount=50,
            reason="manual_grant",
            note="Bonus-Kontingent",
        )
        assert new_balance == 300

        updated_tenant = admin_update_tenant_plan(
            db,
            tenant_id=summary1.admin_tenant_id,
            plan_tier="free",
        )
        assert updated_tenant.plan_tier == "free"
        assert updated_tenant.daily_live_search_limit == 3

        domains = set(db.execute(select(GlobalShop.domain)).scalars().all())
        assert domains == {
            "bio-tee-manufaktur.de",
            "brand-one.myshopify.com",
            "brand-two.myshopify.com",
        }
