import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import logging
import os
import sys
from typing import Any
import uuid

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.auth.security import hash_password, validate_password_strength
from app.db.models.extraction_models import EntityProfile
from app.db.models.registry_models import Domain, WebEntity
from app.db.models.saas_models import (
    CREDIT_LEDGER_REASONS,
    FREE_PLAN_DAILY_LIVE_SEARCH_LIMIT,
    CreditLedgerEntry,
    GlobalContact,
    GlobalShop,
    PlanTierLiteral,
    Tenant,
    TenantUser,
    compute_contact_dedup_key,
)
from app.db.rls import (
    bind_session_rls_context,
    clear_session_rls_context,
    resolve_auth_target_by_email,
)
from app.db.session import SessionLocal
from app.domain_registry.normalizer import normalize_url
from app.scoring.icp_profile import build_default_weber_simon_config

logger = logging.getLogger("fli.seed")

PLAN_DEFAULT_DAILY_LIVE_SEARCH_LIMITS: dict[str, int] = {
    "free": FREE_PLAN_DAILY_LIVE_SEARCH_LIMIT,
    "pro": 100,
    "agency": 1000,
}


@dataclass(frozen=True)
class SeedExecutionSummary:
    legacy_tables_found: bool
    shops_created: int
    shops_updated: int
    shops_skipped: int
    contacts_created: int
    admin_tenant_id: uuid.UUID
    admin_user_id: uuid.UUID
    admin_tenant_created: bool
    credits_granted: int
    admin_credit_balance: int


def _legacy_tables_exist(db: Session) -> bool:
    reg = db.execute(
        text("SELECT to_regclass('registry.domains') IS NOT NULL")
    ).scalar_one()
    return bool(reg)


def _build_tech_stack_json(
    *,
    platform: str | None,
    platform_confidence: Any,
    shop_confidence: Any,
    shipping_carriers: list[Any],
    marketplaces: list[Any],
) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    if platform:
        payload["shop_system"] = platform
    if platform_confidence is not None:
        payload["platform_confidence"] = float(platform_confidence)
    if shop_confidence is not None:
        payload["shop_confidence"] = float(shop_confidence)
    clean_carriers = [str(c).strip() for c in shipping_carriers if str(c).strip()]
    if clean_carriers:
        payload["shipping_carriers"] = clean_carriers
    clean_marketplaces = [str(m).strip() for m in marketplaces if str(m).strip()]
    if clean_marketplaces:
        payload["marketplaces"] = clean_marketplaces
    return payload


def _build_fulfillment_signals_json(profile: EntityProfile) -> dict[str, Any]:
    return {
        "fulfillment_status": profile.fulfillment_status,
        "fulfillment_status_evidence_type": profile.fulfillment_status_evidence_type,
        "daily_parcel_volume": profile.daily_parcel_volume,
        "parcel_volume_range": profile.parcel_volume_range,
        "parcel_volume_evidence_type": profile.parcel_volume_evidence_type,
        "warehouse_type": profile.warehouse_type,
        "return_process": profile.return_process,
        "estimated_sku_bucket": profile.estimated_sku_bucket,
        "estimated_sku_count": profile.estimated_sku_count,
        "sku_count_evidence_type": profile.sku_count_evidence_type,
        "estimated_monthly_orders": profile.estimated_monthly_orders,
        "monthly_order_range": profile.monthly_order_range,
        "monthly_order_evidence_type": profile.monthly_order_evidence_type,
        "shipping_carriers": list(profile.shipping_carriers or []),
        "marketplaces": list(profile.marketplaces or []),
        "growth_signals": list(profile.growth_signals or []),
        "signals": dict(profile.fulfillment_signals or {}),
    }


def migrate_legacy_domains_to_global_shops(
    db: Session,
) -> tuple[bool, int, int, int, int]:
    """
    Übernimmt vorhandene Domains/WebEntities & Crawler-Profile aus den alten
    registry/intelligence-Tabellen normalisiert und ohne Alt-Relationen in
    public.global_shops und public.global_contacts.
    """
    if not _legacy_tables_exist(db):
        return False, 0, 0, 0, 0

    has_profiles_table = bool(
        db.execute(
            text("SELECT to_regclass('intelligence.entity_profiles') IS NOT NULL")
        ).scalar_one()
    )

    candidates: list[tuple[str, Domain, WebEntity | None, EntityProfile | None]] = []

    if has_profiles_table:
        entity_rows = db.execute(
            select(Domain, WebEntity, EntityProfile)
            .join(WebEntity, WebEntity.domain_id == Domain.id)
            .outerjoin(EntityProfile, EntityProfile.web_entity_id == WebEntity.id)
            .order_by(WebEntity.id.asc())
        ).all()
        seen_domain_ids: set[int] = set()
        for dom, ent, prof in entity_rows:
            seen_domain_ids.add(dom.id)
            raw_target = ent.canonical_url or ent.canonical_host or dom.registrable_domain
            candidates.append((raw_target, dom, ent, prof))
    else:
        entity_rows_no_prof = db.execute(
            select(Domain, WebEntity)
            .join(WebEntity, WebEntity.domain_id == Domain.id)
            .order_by(WebEntity.id.asc())
        ).all()
        seen_domain_ids = set()
        for dom, ent in entity_rows_no_prof:
            seen_domain_ids.add(dom.id)
            raw_target = ent.canonical_url or ent.canonical_host or dom.registrable_domain
            candidates.append((raw_target, dom, ent, None))

    # Auch Domains ohne WebEntity berücksichtigen
    all_domains = db.execute(select(Domain).order_by(Domain.id.asc())).scalars().all()
    for dom in all_domains:
        if dom.id not in seen_domain_ids:
            raw_target = dom.canonical_url or dom.registrable_domain
            candidates.append((raw_target, dom, None, None))

    # Deduplizierung nach normalisierter Ziel-Domain (bevorzugt Einträge mit EntityProfile)
    deduped_by_domain: dict[
        str, tuple[str, Domain, WebEntity | None, EntityProfile | None]
    ] = {}
    shops_skipped = 0

    for raw_target, dom, ent, prof in candidates:
        if dom.lifecycle_status in ("excluded", "blocked"):
            shops_skipped += 1
            continue
        try:
            norm = normalize_url(raw_target)
        except ValueError:
            shops_skipped += 1
            continue

        # Für Standard-Domains auf registrable_domain ("example.de") normalisieren
        # (damit www.example.de und example.de denselben Cache-Eintrag teilen),
        # für Hosted-Shops den Shop-Host ("brand.myshopify.com") beibehalten.
        canonical_shop_domain = (
            norm.canonical_host.lower()
            if norm.entity_type == "hosted_shop"
            else norm.registrable_domain.lower()
        )
        existing_entry = deduped_by_domain.get(canonical_shop_domain)
        if existing_entry is None or (existing_entry[3] is None and prof is not None):
            deduped_by_domain[canonical_shop_domain] = (
                norm.canonical_url,
                dom,
                ent,
                prof,
            )

    now = datetime.now(timezone.utc)
    shops_created = 0
    shops_updated = 0
    contacts_created = 0

    for shop_domain, (canonical_url, dom, ent, prof) in deduped_by_domain.items():
        shop = db.execute(
            select(GlobalShop).where(GlobalShop.domain == shop_domain)
        ).scalar_one_or_none()

        detected_system = (
            (prof.detected_platform if prof and prof.detected_platform else None)
            or (ent.platform if ent and ent.platform else None)
        )
        country_code = (
            (prof.country_code if prof and prof.country_code else None)
            or dom.country_code
        )
        is_ecom = bool(
            (prof.is_ecommerce_shop if prof is not None else False)
            or (dom.is_shop if dom.is_shop is not None else False)
        )
        tech_stack = (
            _build_tech_stack_json(
                platform=detected_system,
                platform_confidence=prof.platform_confidence,
                shop_confidence=prof.shop_confidence,
                shipping_carriers=list(prof.shipping_carriers or []),
                marketplaces=list(prof.marketplaces or []),
            )
            if prof is not None
            else ({"shop_system": detected_system} if detected_system else {})
        )
        fulfillment_signals = (
            _build_fulfillment_signals_json(prof) if prof is not None else {}
        )
        crawler_fetched_at = prof.extracted_at if prof is not None else None

        if shop is None:
            shop = GlobalShop(
                domain=shop_domain,
                canonical_url=canonical_url,
                company_name=prof.legal_name if prof else None,
                legal_form=prof.legal_form if prof else None,
                vat_id=prof.vat_id if prof else None,
                country_code=country_code,
                postal_code=prof.postal_code if prof else None,
                city=prof.city if prof else None,
                shop_system=detected_system,
                is_ecommerce_shop=is_ecom,
                tech_stack=tech_stack,
                fulfillment_signals=fulfillment_signals,
                crawler_fetched_at=crawler_fetched_at,
                created_at=now,
                updated_at=now,
            )
            db.add(shop)
            db.flush()
            shops_created += 1
        else:
            if prof is not None:
                shop.company_name = shop.company_name or prof.legal_name
                shop.legal_form = shop.legal_form or prof.legal_form
                shop.vat_id = shop.vat_id or prof.vat_id
                shop.postal_code = shop.postal_code or prof.postal_code
                shop.city = shop.city or prof.city
                shop.shop_system = shop.shop_system or detected_system
                shop.is_ecommerce_shop = shop.is_ecommerce_shop or is_ecom
                if not shop.tech_stack and tech_stack:
                    shop.tech_stack = tech_stack
                if not shop.fulfillment_signals and fulfillment_signals:
                    shop.fulfillment_signals = fulfillment_signals
                if shop.crawler_fetched_at is None and crawler_fetched_at is not None:
                    shop.crawler_fetched_at = crawler_fetched_at
            shop.country_code = shop.country_code or country_code
            shop.canonical_url = shop.canonical_url or canonical_url
            shop.updated_at = now
            shops_updated += 1

        if prof is not None:
            contacts_created += _seed_contacts_from_profile(
                db,
                shop_id=shop.id,
                profile=prof,
                now=now,
            )

    return True, shops_created, shops_updated, shops_skipped, contacts_created


def _seed_contacts_from_profile(
    db: Session,
    *,
    shop_id: uuid.UUID,
    profile: EntityProfile,
    now: datetime,
) -> int:
    existing_keys = set(
        db.execute(
            select(GlobalContact.dedup_key).where(GlobalContact.shop_id == shop_id)
        )
        .scalars()
        .all()
    )
    created = 0

    clean_phones = [
        str(p).strip()
        for p in (profile.contact_phones or [])
        if isinstance(p, str) and p.strip()
    ]
    primary_phone = clean_phones[0][:64] if clean_phones else None

    for dm in profile.decision_makers or []:
        if not isinstance(dm, dict):
            continue
        full_name = str(dm.get("name") or "").strip() or None
        role = str(dm.get("role") or "").strip() or None
        email = str(dm.get("email") or "").strip().lower() or None
        linkedin_url = str(dm.get("linkedin_url") or "").strip() or None
        if not full_name and not email:
            continue
        dedup_key = compute_contact_dedup_key(
            full_name=full_name,
            email=email,
            role=role,
        )
        if dedup_key in existing_keys:
            continue
        existing_keys.add(dedup_key)
        db.add(
            GlobalContact(
                shop_id=shop_id,
                dedup_key=dedup_key,
                full_name=full_name,
                role=role,
                email=email,
                phone=primary_phone if created == 0 else None,
                linkedin_url=linkedin_url,
                is_opted_out=False,
                verified_at=profile.extracted_at,
                created_at=now,
                updated_at=now,
            )
        )
        created += 1

    for idx, raw_email in enumerate(profile.contact_emails or []):
        if not isinstance(raw_email, str) or not raw_email.strip():
            continue
        email = raw_email.strip().lower()
        dedup_key = compute_contact_dedup_key(full_name=None, email=email, role=None)
        if dedup_key in existing_keys:
            continue
        existing_keys.add(dedup_key)
        db.add(
            GlobalContact(
                shop_id=shop_id,
                dedup_key=dedup_key,
                full_name=None,
                role="Allgemeiner Kontakt",
                email=email,
                phone=primary_phone if (created == 0 and idx == 0) else None,
                linkedin_url=None,
                is_opted_out=False,
                verified_at=profile.extracted_at,
                created_at=now,
                updated_at=now,
            )
        )
        created += 1

    return created


def ensure_initial_admin_tenant(
    db: Session,
    *,
    admin_email: str,
    admin_password: str,
    admin_full_name: str = "System Administrator",
    admin_tenant_name: str = "Weber-Simon Fulfillment (Admin)",
    plan_tier: PlanTierLiteral = "agency",
    initial_credits: int = 500,
) -> tuple[uuid.UUID, uuid.UUID, bool, int, int]:
    """
    Legt idempotent den initialen Admin-Mandanten + Owner-User unter aktivem RLS-Kontext
    an und schreibt das Startguthaben über das append-only credit_ledger gut.
    """
    clean_email = admin_email.strip().lower()
    now = datetime.now(timezone.utc)

    resolved = resolve_auth_target_by_email(db, clean_email)
    if resolved is not None:
        bind_session_rls_context(db, resolved.tenant_id, enforce_role=True)
        tenant = db.execute(
            select(Tenant).where(Tenant.id == resolved.tenant_id)
        ).scalar_one()
        return tenant.id, resolved.user_id, False, 0, tenant.credit_balance

    validate_password_strength(admin_password, email=clean_email)
    new_tenant_id = uuid.uuid4()
    new_user_id = uuid.uuid4()

    # RLS-Kontext vor INSERT auf die neue Tenant-UUID setzen -> erfüllt WITH CHECK unter fli_rls_user
    bind_session_rls_context(db, new_tenant_id, enforce_role=True)

    tenant = Tenant(
        id=new_tenant_id,
        name=admin_tenant_name.strip(),
        slug=f"admin-{str(new_tenant_id)[:8]}",
        plan_tier=plan_tier,
        credit_balance=0,
        daily_live_search_limit=PLAN_DEFAULT_DAILY_LIVE_SEARCH_LIMITS.get(plan_tier, 1000),
        icp_weights=build_default_weber_simon_config().model_dump(mode="json"),
        is_system_admin=True,
        created_at=now,
        updated_at=now,
    )
    db.add(tenant)
    db.flush()

    owner = TenantUser(
        id=new_user_id,
        tenant_id=new_tenant_id,
        email=clean_email,
        full_name=admin_full_name.strip(),
        password_hash=hash_password(admin_password),
        role="owner",
        is_active=True,
        failed_login_attempts=0,
        password_changed_at=now,
        created_at=now,
        updated_at=now,
    )
    db.add(owner)
    db.flush()

    granted = 0
    if initial_credits > 0:
        db.add(
            CreditLedgerEntry(
                tenant_id=new_tenant_id,
                amount=initial_credits,
                reason="manual_grant",
                note="Initiale Admin-Tenant Seed-Gutschrift",
                created_by_user_id=new_user_id,
                created_at=now,
            )
        )
        db.flush()
        granted = initial_credits

    db.refresh(tenant)
    return tenant.id, owner.id, True, granted, tenant.credit_balance


def seed_saas_from_legacy(
    db: Session,
    *,
    admin_email: str,
    admin_password: str,
    admin_full_name: str = "System Administrator",
    admin_tenant_name: str = "Weber-Simon Fulfillment (Admin)",
    plan_tier: PlanTierLiteral = "agency",
    initial_credits: int = 500,
) -> SeedExecutionSummary:
    (
        legacy_found,
        shops_created,
        shops_updated,
        shops_skipped,
        contacts_created,
    ) = migrate_legacy_domains_to_global_shops(db)

    try:
        (
            tenant_id,
            user_id,
            tenant_created,
            credits_granted,
            credit_balance,
        ) = ensure_initial_admin_tenant(
            db,
            admin_email=admin_email,
            admin_password=admin_password,
            admin_full_name=admin_full_name,
            admin_tenant_name=admin_tenant_name,
            plan_tier=plan_tier,
            initial_credits=initial_credits,
        )
        db.commit()
    finally:
        clear_session_rls_context(db)

    return SeedExecutionSummary(
        legacy_tables_found=legacy_found,
        shops_created=shops_created,
        shops_updated=shops_updated,
        shops_skipped=shops_skipped,
        contacts_created=contacts_created,
        admin_tenant_id=tenant_id,
        admin_user_id=user_id,
        admin_tenant_created=tenant_created,
        credits_granted=credits_granted,
        admin_credit_balance=credit_balance,
    )


def admin_grant_tenant_credits(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    amount: int,
    reason: str = "manual_grant",
    external_payment_id: str | None = None,
    note: str | None = None,
) -> int:
    if amount == 0:
        raise ValueError("Credit-Betrag darf nicht 0 sein.")
    if reason not in CREDIT_LEDGER_REASONS:
        raise ValueError(f"Ungültiger Ledger-Grund '{reason}'.")

    bind_session_rls_context(db, tenant_id, enforce_role=True)
    try:
        tenant = db.execute(
            select(Tenant).where(Tenant.id == tenant_id).with_for_update()
        ).scalar_one_or_none()
        if tenant is None:
            raise LookupError(f"Tenant {tenant_id} nicht gefunden.")

        db.add(
            CreditLedgerEntry(
                tenant_id=tenant_id,
                amount=amount,
                reason=reason,
                external_payment_id=external_payment_id,
                note=note,
                created_at=datetime.now(timezone.utc),
            )
        )
        db.commit()
        db.refresh(tenant)
        return tenant.credit_balance
    finally:
        clear_session_rls_context(db)


def admin_update_tenant_plan(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    plan_tier: PlanTierLiteral,
    daily_live_search_limit: int | None = None,
) -> Tenant:
    bind_session_rls_context(db, tenant_id, enforce_role=True)
    try:
        tenant = db.execute(
            select(Tenant).where(Tenant.id == tenant_id).with_for_update()
        ).scalar_one_or_none()
        if tenant is None:
            raise LookupError(f"Tenant {tenant_id} nicht gefunden.")

        tenant.plan_tier = plan_tier
        tenant.daily_live_search_limit = (
            daily_live_search_limit
            if daily_live_search_limit is not None
            else PLAN_DEFAULT_DAILY_LIVE_SEARCH_LIMITS[plan_tier]
        )
        tenant.updated_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(tenant)
        return tenant
    finally:
        clear_session_rls_context(db)


def _build_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="SaaS Legacy-Domain-Seed & Admin-Verwaltung (Plan/Credits)."
    )
    subparsers = parser.add_subparsers(dest="command")

    seed_cmd = subparsers.add_parser(
        "seed",
        help="Übernimmt Legacy-Domains in global_shops und legt den Admin-Tenant an.",
    )
    seed_cmd.add_argument(
        "--admin-email",
        default=os.environ.get("SAAS_ADMIN_EMAIL", "admin@weber-simon.de"),
    )
    seed_cmd.add_argument(
        "--admin-password",
        default=os.environ.get("SAAS_ADMIN_PASSWORD", "ChangeMe-SaaS-2026!"),
    )
    seed_cmd.add_argument(
        "--admin-name",
        default=os.environ.get("SAAS_ADMIN_NAME", "Simon Weber"),
    )
    seed_cmd.add_argument(
        "--tenant-name",
        default=os.environ.get("SAAS_ADMIN_TENANT", "Weber-Simon Fulfillment"),
    )
    seed_cmd.add_argument(
        "--plan",
        choices=["free", "pro", "agency"],
        default="agency",
    )
    seed_cmd.add_argument("--initial-credits", type=int, default=500)

    grant_cmd = subparsers.add_parser(
        "grant-credits",
        help="Bucht einem Mandanten Credits über das credit_ledger ein/ab.",
    )
    grant_cmd.add_argument("--tenant-id", required=True, type=uuid.UUID)
    grant_cmd.add_argument("--amount", required=True, type=int)
    grant_cmd.add_argument(
        "--reason",
        choices=list(CREDIT_LEDGER_REASONS),
        default="manual_grant",
    )
    grant_cmd.add_argument("--external-payment-id", default=None)
    grant_cmd.add_argument("--note", default=None)

    plan_cmd = subparsers.add_parser(
        "set-plan",
        help="Ändert den Plan-Tier (free/pro/agency) eines Mandanten.",
    )
    plan_cmd.add_argument("--tenant-id", required=True, type=uuid.UUID)
    plan_cmd.add_argument("--plan", required=True, choices=["free", "pro", "agency"])
    plan_cmd.add_argument("--daily-live-search-limit", type=int, default=None)

    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    args_list = list(argv) if argv is not None else sys.argv[1:]
    if not args_list or args_list[0].startswith("--"):
        args_list = ["seed", *args_list]

    parser = _build_cli_parser()
    args = parser.parse_args(args_list)

    with SessionLocal() as db:
        if args.command == "seed":
            summary = seed_saas_from_legacy(
                db,
                admin_email=args.admin_email,
                admin_password=args.admin_password,
                admin_full_name=args.admin_name,
                admin_tenant_name=args.tenant_name,
                plan_tier=args.plan,
                initial_credits=args.initial_credits,
            )
            logger.info(
                "SaaS-Seed abgeschlossen: shops_created=%d shops_updated=%d "
                "shops_skipped=%d contacts_created=%d admin_tenant_id=%s "
                "admin_created=%s credit_balance=%d",
                summary.shops_created,
                summary.shops_updated,
                summary.shops_skipped,
                summary.contacts_created,
                summary.admin_tenant_id,
                summary.admin_tenant_created,
                summary.admin_credit_balance,
            )
            return 0

        if args.command == "grant-credits":
            new_balance = admin_grant_tenant_credits(
                db,
                tenant_id=args.tenant_id,
                amount=args.amount,
                reason=args.reason,
                external_payment_id=args.external_payment_id,
                note=args.note,
            )
            logger.info(
                "Credit-Buchung erfolgreich: tenant_id=%s delta=%+d neuer_saldo=%d",
                args.tenant_id,
                args.amount,
                new_balance,
            )
            return 0

        if args.command == "set-plan":
            tenant = admin_update_tenant_plan(
                db,
                tenant_id=args.tenant_id,
                plan_tier=args.plan,
                daily_live_search_limit=args.daily_live_search_limit,
            )
            logger.info(
                "Plan aktualisiert: tenant_id=%s plan_tier=%s daily_live_search_limit=%d",
                tenant.id,
                tenant.plan_tier,
                tenant.daily_live_search_limit,
            )
            return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
