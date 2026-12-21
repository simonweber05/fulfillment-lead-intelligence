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


def should_unmask_contacts(
    *,
    plan_tier: str,
    is_unlocked: bool,
    is_system_admin: bool = False,
) -> bool:
    if is_system_admin:
        return True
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


def _sanitize_masked_breakdown(
    breakdown: dict,
    contacts: list[GlobalContact],
) -> dict:
    if not breakdown:
        return {}
    sensitive_tokens: list[str] = []
    for c in contacts:
        for val in (c.full_name, c.email, c.phone, c.linkedin_url):
            if val and val.strip():
                sensitive_tokens.append(val.strip())
        if c.full_name:
            for part in c.full_name.split():
                if len(part.strip()) >= 3:
                    sensitive_tokens.append(part.strip())

    # Längere Tokens zuerst ersetzen, damit vollständige Namen vor Einzelwörtern maskiert werden
    ordered_tokens = sorted(set(sensitive_tokens), key=len, reverse=True)
    cleaned = dict(breakdown)
    raw_reasons = cleaned.get("reasons")
    if isinstance(raw_reasons, list) and ordered_tokens:
        masked_reasons = []
        for item in raw_reasons:
            if isinstance(item, dict) and isinstance(item.get("reason"), str):
                r_copy = dict(item)
                txt = r_copy["reason"]
                for tok in ordered_tokens:
                    txt = txt.replace(tok, MASK_PLACEHOLDER)
                r_copy["reason"] = txt
                masked_reasons.append(r_copy)
            else:
                masked_reasons.append(item)
        cleaned["reasons"] = masked_reasons
    return cleaned


def serialize_shop_for_tenant(
    shop: GlobalShop,
    *,
    active_contacts: list[GlobalContact],
    profile: TenantShopProfile | None,
    plan_tier: str,
    is_system_admin: bool = False,
    computed_icp_score: object | None = None,
    computed_icp_breakdown: dict | None = None,
) -> SaasShopRead:
    # Defense-in-depth: filtert widersprochene Kontakte zusätzlich zur SQL-WHERE-Klausel heraus
    safe_contacts = [c for c in active_contacts if not c.is_opted_out]
    is_unlocked = bool(is_system_admin or (profile is not None and profile.is_unlocked))
    unmasked = should_unmask_contacts(
        plan_tier=plan_tier,
        is_unlocked=is_unlocked,
        is_system_admin=is_system_admin,
    )

    sanitized_signals = dict(shop.fulfillment_signals or {})
    if not unmasked:
        for list_key in ("contact_phones", "contact_emails", "decision_makers"):
            if list_key in sanitized_signals:
                raw_vals = sanitized_signals.get(list_key) or []
                sanitized_signals[list_key] = [
                    MASK_PLACEHOLDER for _ in raw_vals if _
                ]

    effective_score = (
        profile.icp_score
        if (profile is not None and profile.icp_score is not None)
        else computed_icp_score
    )
    effective_breakdown = (
        dict(profile.icp_breakdown)
        if (profile is not None and profile.icp_breakdown)
        else dict(computed_icp_breakdown or {})
    )
    if not unmasked:
        effective_breakdown = _sanitize_masked_breakdown(
            effective_breakdown,
            safe_contacts,
        )

    overlay = (
        SaasShopOverlayRead(
            profile_id=profile.id,
            icp_score=effective_score,  # type: ignore[arg-type]
            icp_breakdown=effective_breakdown,
            is_unlocked=bool(profile.is_unlocked or is_system_admin),
            unlocked_at=profile.unlocked_at,
            is_blacklisted=profile.is_blacklisted,
            notes=profile.notes,
            hubspot_company_id=profile.hubspot_company_id,
            hubspot_sync_status=profile.hubspot_sync_status,
            hubspot_synced_at=profile.hubspot_synced_at,
        )
        if profile is not None
        else SaasShopOverlayRead(
            icp_score=effective_score,  # type: ignore[arg-type]
            icp_breakdown=effective_breakdown,
            is_unlocked=bool(is_system_admin),
        )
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
