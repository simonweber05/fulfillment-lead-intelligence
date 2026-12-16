from app.db.models.saas_models import (
    GlobalContact,
    GlobalShop,
    TenantShopProfile,
)
from app.dtos.saas import (
    SaasContactRead,
    SaasShopOverlayRead,
    SaasShopRead,
)

MASK_PLACEHOLDER = "***"


def should_unmask_contacts(*, plan_tier: str, is_unlocked: bool) -> bool:
    return plan_tier in ("pro", "agency") and bool(is_unlocked)


def serialize_contact(
    contact: GlobalContact,
    *,
    unmasked: bool,
) -> SaasContactRead:
    if contact.is_opted_out:
        raise ValueError("DSGVO-Verstoß verhindert: Opt-out-Kontakt darf nicht serialisiert werden.")

    if unmasked:
        return SaasContactRead(
            id=contact.id,
            full_name=contact.full_name,
            role=contact.role,
            email=contact.email,
            phone=contact.phone,
            linkedin_url=contact.linkedin_url,
            is_masked=False,
            verified_at=contact.verified_at,
        )

    return SaasContactRead(
        id=contact.id,
        full_name=MASK_PLACEHOLDER if contact.full_name else None,
        role=contact.role,
        email=MASK_PLACEHOLDER if contact.email else None,
        phone=MASK_PLACEHOLDER if contact.phone else None,
        linkedin_url=MASK_PLACEHOLDER if contact.linkedin_url else None,
        is_masked=True,
        verified_at=contact.verified_at,
    )


def serialize_shop_for_tenant(
    shop: GlobalShop,
    *,
    active_contacts: list[GlobalContact],
    profile: TenantShopProfile | None,
    plan_tier: str,
) -> SaasShopRead:
    # Defense-in-depth: filtert widersprochene Kontakte zusätzlich zur SQL-WHERE-Klausel heraus
    safe_contacts = [c for c in active_contacts if not c.is_opted_out]
    is_unlocked = bool(profile is not None and profile.is_unlocked)
    unmasked = should_unmask_contacts(plan_tier=plan_tier, is_unlocked=is_unlocked)

    sanitized_signals = dict(shop.fulfillment_signals or {})
    if not unmasked and "contact_phones" in sanitized_signals:
        raw_phones = sanitized_signals.get("contact_phones") or []
        sanitized_signals["contact_phones"] = [
            MASK_PLACEHOLDER for _ in raw_phones if _
        ]

    overlay = (
        SaasShopOverlayRead(
            profile_id=profile.id,
            icp_score=profile.icp_score,
            icp_breakdown=dict(profile.icp_breakdown or {}),
            is_unlocked=profile.is_unlocked,
            unlocked_at=profile.unlocked_at,
            is_blacklisted=profile.is_blacklisted,
            notes=profile.notes,
            hubspot_company_id=profile.hubspot_company_id,
            hubspot_sync_status=profile.hubspot_sync_status,
            hubspot_synced_at=profile.hubspot_synced_at,
        )
        if profile is not None
        else SaasShopOverlayRead()
    )

    return SaasShopRead(
        id=shop.id,
        domain=shop.domain,
        canonical_url=shop.canonical_url,
        company_name=shop.company_name,
        legal_form=shop.legal_form,
        vat_id=shop.vat_id,
        country_code=shop.country_code,
        postal_code=shop.postal_code,
        city=shop.city,
        shop_system=shop.shop_system,
        is_ecommerce_shop=shop.is_ecommerce_shop,
        tech_stack=dict(shop.tech_stack or {}),
        fulfillment_signals=sanitized_signals,
        traffic_estimate=shop.traffic_estimate,
        dataforseo_fetched_at=shop.dataforseo_fetched_at,
        crawler_fetched_at=shop.crawler_fetched_at,
        contacts_available_count=len(safe_contacts),
        contacts_masked=not unmasked,
        contacts=[serialize_contact(c, unmasked=unmasked) for c in safe_contacts],
        tenant_profile=overlay,
    )
