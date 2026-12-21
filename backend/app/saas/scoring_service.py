from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models.saas_models import (
    GlobalContact,
    GlobalShop,
    Tenant,
    TenantShopProfile,
)
from app.db.rls import bind_session_rls_context, clear_session_rls_context
from app.dtos.icp_profiles import IcpProfileConfig
from app.scoring.engine import evaluate_icp_score
from app.scoring.revenue import RevenueEstimate, calculate_revenue_potential
from app.scoring.types import ScoringInput, ScoringResult


class PlanFeatureForbiddenError(PermissionError):
    """Wird ausgelöst, wenn der aktuelle Plan-Tier ein Feature nicht freischaltet."""


def build_scoring_input_for_global_shop(
    shop: GlobalShop,
    active_contacts: list[GlobalContact],
    *,
    is_blacklisted: bool = False,
) -> ScoringInput:
    tech = shop.tech_stack or {}
    fs = shop.fulfillment_signals or {}

    raw_shop_conf = tech.get("shop_confidence")
    if raw_shop_conf is not None:
        shop_conf = Decimal(str(raw_shop_conf))
    elif shop.is_ecommerce_shop:
        shop_conf = Decimal("0.850")
    else:
        shop_conf = Decimal("0.000")

    emails = [c.email for c in active_contacts if c.email]
    phones = [c.phone for c in active_contacts if c.phone]
    for extra_phone in fs.get("contact_phones") or []:
        if isinstance(extra_phone, str) and extra_phone.strip() and extra_phone not in phones:
            phones.append(extra_phone.strip())

    decision_makers = [
        {"name": c.full_name, "role": c.role or ""}
        for c in active_contacts
        if c.full_name
    ]

    carriers = list(
        fs.get("shipping_carriers")
        or tech.get("shipping_carriers")
        or []
    )
    marketplaces = list(
        fs.get("marketplaces")
        or tech.get("marketplaces")
        or []
    )
    is_german = bool(
        fs.get("is_german_relevant")
        or (shop.country_code or "").upper() in {"DE", "AT", "CH"}
        or shop.domain.lower().endswith((".de", ".at", ".ch"))
    )

    return ScoringInput(
        domain_lifecycle_status="active",
        has_active_exclusion=is_blacklisted,
        is_ecommerce_shop=shop.is_ecommerce_shop,
        shop_confidence=shop_conf,
        detected_platform=shop.shop_system,
        is_german_relevant=is_german,
        legal_form=shop.legal_form,
        vat_id=shop.vat_id,
        registration_number=fs.get("registration_number"),
        postal_code=shop.postal_code,
        city=shop.city,
        contact_emails=emails,
        contact_phones=phones,
        decision_makers=decision_makers,
        shipping_carriers=carriers,
        fulfillment_signals=dict(fs.get("signals") or {}),
        fulfillment_status=str(fs.get("fulfillment_status") or "unknown"),
        fulfillment_status_evidence_type=str(
            fs.get("fulfillment_status_evidence_type") or "unknown"
        ),
        daily_parcel_volume=fs.get("daily_parcel_volume"),
        parcel_volume_range=str(fs.get("parcel_volume_range") or "unknown"),
        parcel_volume_evidence_type=str(
            fs.get("parcel_volume_evidence_type") or "unknown"
        ),
        estimated_monthly_orders=fs.get("estimated_monthly_orders"),
        monthly_order_range=str(fs.get("monthly_order_range") or "unknown"),
        monthly_order_evidence_type=str(
            fs.get("monthly_order_evidence_type") or "unknown"
        ),
        estimated_sku_count=fs.get("estimated_sku_count"),
        sku_count_evidence_type=str(fs.get("sku_count_evidence_type") or "unknown"),
        warehouse_type=str(fs.get("warehouse_type") or "unknown"),
        return_process=str(fs.get("return_process") or "unknown"),
        marketplaces=marketplaces,
        growth_signals=list(fs.get("growth_signals") or []),
        estimated_sku_bucket=str(fs.get("estimated_sku_bucket") or "unknown"),
    )


def compute_revenue_for_global_shop(
    shop: GlobalShop,
    cfg: IcpProfileConfig,
) -> RevenueEstimate:
    fs = shop.fulfillment_signals or {}
    return calculate_revenue_potential(
        daily_parcel_volume=fs.get("daily_parcel_volume"),
        parcel_volume_range=str(fs.get("parcel_volume_range") or "unknown"),
        estimated_monthly_orders=fs.get("estimated_monthly_orders"),
        monthly_order_range=str(fs.get("monthly_order_range") or "unknown"),
        working_days_per_month=cfg.working_days_per_month,
        pick_pack_fee_eur=Decimal(str(cfg.pick_pack_fee_eur)),
        monthly_storage_fee_eur=Decimal(str(cfg.monthly_storage_fee_eur)),
        monthly_base_fee_eur=Decimal(str(cfg.monthly_base_fee_eur)),
        target_monthly_revenue_eur=Decimal(str(cfg.target_monthly_revenue_eur)),
    )


def serialize_icp_breakdown(
    result: ScoringResult,
    *,
    revenue: RevenueEstimate | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "scoring_version": result.scoring_version,
        "total_score": float(result.total_score),
        "fit_score": float(result.fit_score),
        "intent_score": float(result.intent_score),
        "confidence_score": float(result.confidence_score),
        "tier": result.tier,
        "lead_type": result.lead_type,
        "is_qualified_lead": result.is_qualified_lead,
        "sales_recommendation": result.sales_recommendation,
        "dimension_scores": dict(result.dimension_scores),
        "disqualification_reasons": list(result.disqualification_reasons),
        "reasons": [r.to_dict() for r in result.score_reasons],
    }
    if revenue is not None:
        payload["estimated_monthly_parcels"] = revenue.estimated_monthly_parcels
        payload["estimated_monthly_revenue_eur"] = (
            float(revenue.estimated_monthly_revenue_eur)
            if revenue.estimated_monthly_revenue_eur is not None
            else None
        )
        payload["revenue_potential_score"] = float(revenue.revenue_potential_score)
        payload["revenue_calculation_breakdown"] = dict(revenue.breakdown)
    return payload


def evaluate_shop_for_tenant_weights(
    *,
    shop: GlobalShop,
    active_contacts: list[GlobalContact],
    icp_weights: dict[str, Any] | None,
    is_blacklisted: bool = False,
) -> ScoringResult:
    cfg = IcpProfileConfig.model_validate(icp_weights or {})
    scoring_input = build_scoring_input_for_global_shop(
        shop,
        active_contacts,
        is_blacklisted=is_blacklisted,
    )
    return evaluate_icp_score(scoring_input, profile_config=cfg)


def evaluate_shop_and_breakdown_for_tenant(
    *,
    shop: GlobalShop,
    active_contacts: list[GlobalContact],
    icp_weights: dict[str, Any] | None,
    is_blacklisted: bool = False,
) -> tuple[ScoringResult, dict[str, Any]]:
    cfg = IcpProfileConfig.model_validate(icp_weights or {})
    scoring_input = build_scoring_input_for_global_shop(
        shop,
        active_contacts,
        is_blacklisted=is_blacklisted,
    )
    result = evaluate_icp_score(scoring_input, profile_config=cfg)
    revenue = compute_revenue_for_global_shop(shop, cfg)
    return result, serialize_icp_breakdown(result, revenue=revenue)


class TenantScoringService:
    """
    Berechnet und speichert mandantenspezifische ICP-Scores (tenant_shop_profiles)
    auf Basis des globalen Shop-Caches und der individuellen tenants.icp_weights.
    """

    def __init__(self, db: Session) -> None:
        self._db = db

    def _load_active_contacts(self, shop_id: uuid.UUID) -> list[GlobalContact]:
        return list(
            self._db.execute(
                select(GlobalContact).where(
                    GlobalContact.shop_id == shop_id,
                    GlobalContact.is_opted_out.is_(False),
                )
            )
            .scalars()
            .all()
        )

    def score_shop_for_tenant(
        self,
        *,
        tenant_id: uuid.UUID,
        shop_id: uuid.UUID,
    ) -> TenantShopProfile:
        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            tenant = self._db.get(Tenant, tenant_id)
            if tenant is None:
                raise LookupError(f"Tenant {tenant_id} nicht gefunden.")

            shop = self._db.get(GlobalShop, shop_id)
            if shop is None:
                raise LookupError(f"GlobalShop {shop_id} nicht gefunden.")

            active_contacts = self._load_active_contacts(shop_id)
            profile = self._db.execute(
                select(TenantShopProfile).where(
                    TenantShopProfile.tenant_id == tenant_id,
                    TenantShopProfile.shop_id == shop_id,
                )
            ).scalar_one_or_none()

            is_blacklisted = profile.is_blacklisted if profile is not None else False
            result, breakdown = evaluate_shop_and_breakdown_for_tenant(
                shop=shop,
                active_contacts=active_contacts,
                icp_weights=tenant.icp_weights,
                is_blacklisted=is_blacklisted,
            )
            now = datetime.now(timezone.utc)

            if profile is None:
                profile = TenantShopProfile(
                    tenant_id=tenant_id,
                    shop_id=shop_id,
                    icp_score=result.total_score,
                    icp_breakdown=breakdown,
                    is_unlocked=False,
                    is_blacklisted=False,
                    created_at=now,
                    updated_at=now,
                )
                self._db.add(profile)
            else:
                profile.icp_score = result.total_score
                profile.icp_breakdown = breakdown
                profile.updated_at = now

            self._db.commit()
            self._db.refresh(profile)
            self._db.expunge(profile)
            return profile
        finally:
            clear_session_rls_context(self._db)

    def update_tenant_icp_weights(
        self,
        *,
        tenant_id: uuid.UUID,
        config: IcpProfileConfig,
        rescore_existing_profiles: bool = True,
    ) -> tuple[IcpProfileConfig, int]:
        """
        Speichert individuelle ICP-Gewichte für Pro-/Agency-Mandanten und bewertet
        bestehende Shop-Profile dieses Mandanten isoliert neu.
        """
        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            tenant = self._db.execute(
                select(Tenant).where(Tenant.id == tenant_id).with_for_update()
            ).scalar_one_or_none()
            if tenant is None:
                raise LookupError(f"Tenant {tenant_id} nicht gefunden.")

            if tenant.plan_tier == "free" and not tenant.is_system_admin:
                raise PlanFeatureForbiddenError(
                    "Individuelles ICP-Scoring ist ab dem Pro-Plan verfügbar."
                )

            now = datetime.now(timezone.utc)
            serialized_cfg = config.model_dump(mode="json")
            tenant.icp_weights = serialized_cfg
            tenant.updated_at = now

            rescored_count = 0
            if rescore_existing_profiles:
                profiles = (
                    self._db.execute(
                        select(TenantShopProfile).where(
                            TenantShopProfile.tenant_id == tenant_id
                        )
                    )
                    .scalars()
                    .all()
                )
                for prof in profiles:
                    shop = self._db.get(GlobalShop, prof.shop_id)
                    if shop is None:
                        continue
                    active_contacts = self._load_active_contacts(shop.id)
                    res, breakdown = evaluate_shop_and_breakdown_for_tenant(
                        shop=shop,
                        active_contacts=active_contacts,
                        icp_weights=serialized_cfg,
                        is_blacklisted=prof.is_blacklisted,
                    )
                    prof.icp_score = res.total_score
                    prof.icp_breakdown = breakdown
                    prof.updated_at = now
                    rescored_count += 1

            self._db.commit()
            return config, rescored_count
        finally:
            clear_session_rls_context(self._db)

    def get_tenant_icp_weights(self, *, tenant_id: uuid.UUID) -> IcpProfileConfig:
        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            tenant = self._db.get(Tenant, tenant_id)
            if tenant is None:
                raise LookupError(f"Tenant {tenant_id} nicht gefunden.")
            return IcpProfileConfig.model_validate(tenant.icp_weights or {})
        finally:
            clear_session_rls_context(self._db)

    def score_all_shops_for_tenant(
        self,
        *,
        tenant_id: uuid.UUID,
        limit: int = 2000,
    ) -> int:
        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            tenant = self._db.get(Tenant, tenant_id)
            if tenant is None:
                raise LookupError(f"Tenant {tenant_id} nicht gefunden.")

            shops = list(
                self._db.execute(
                    select(GlobalShop)
                    .order_by(GlobalShop.updated_at.desc())
                    .limit(limit)
                )
                .scalars()
                .all()
            )
            if not shops:
                return 0

            shop_ids = [s.id for s in shops]
            contacts = (
                self._db.execute(
                    select(GlobalContact).where(
                        GlobalContact.shop_id.in_(shop_ids),
                        GlobalContact.is_opted_out.is_(False),
                    )
                )
                .scalars()
                .all()
            )
            contacts_by_shop: dict[uuid.UUID, list[GlobalContact]] = {}
            for c in contacts:
                contacts_by_shop.setdefault(c.shop_id, []).append(c)

            existing_profiles = (
                self._db.execute(
                    select(TenantShopProfile).where(
                        TenantShopProfile.tenant_id == tenant_id,
                        TenantShopProfile.shop_id.in_(shop_ids),
                    )
                )
                .scalars()
                .all()
            )
            profile_by_shop = {p.shop_id: p for p in existing_profiles}
            now = datetime.now(timezone.utc)
            rescored = 0

            for shop in shops:
                prof = profile_by_shop.get(shop.id)
                is_blacklisted = prof.is_blacklisted if prof is not None else False
                res, breakdown = evaluate_shop_and_breakdown_for_tenant(
                    shop=shop,
                    active_contacts=contacts_by_shop.get(shop.id, []),
                    icp_weights=tenant.icp_weights,
                    is_blacklisted=is_blacklisted,
                )
                if prof is None:
                    self._db.add(
                        TenantShopProfile(
                            tenant_id=tenant_id,
                            shop_id=shop.id,
                            icp_score=res.total_score,
                            icp_breakdown=breakdown,
                            is_unlocked=False,
                            is_blacklisted=False,
                            created_at=now,
                            updated_at=now,
                        )
                    )
                else:
                    prof.icp_score = res.total_score
                    prof.icp_breakdown = breakdown
                    prof.updated_at = now
                rescored += 1

            self._db.commit()
            return rescored
        finally:
            clear_session_rls_context(self._db)
