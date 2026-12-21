from collections import defaultdict
import csv
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import io
from typing import Literal
import uuid

from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.models.saas_models import (
    GlobalContact,
    GlobalSearchCache,
    GlobalShop,
    Tenant,
    TenantList,
    TenantListItem,
    TenantShopProfile,
)
from app.db.rls import bind_session_rls_context, clear_session_rls_context
from app.dtos.icp_profiles import IcpProfileConfig
from app.dtos.saas import (
    SaasOverviewResponse,
    SaasPlatformCount,
    SaasShopListResponse,
    SaasShopOverlayUpdateRequest,
    SaasShopRead,
    TenantListDetailRead,
    TenantListRead,
)
from app.saas.masking import serialize_shop_for_tenant
from app.saas.scoring_service import (
    PlanFeatureForbiddenError,
    compute_revenue_for_global_shop,
    evaluate_shop_and_breakdown_for_tenant,
)

SAAS_CSV_EXPORT_COLUMNS: tuple[str, ...] = (
    "domain",
    "canonical_url",
    "company_name",
    "legal_form",
    "vat_id",
    "country_code",
    "postal_code",
    "city",
    "shop_system",
    "traffic_estimate",
    "icp_score",
    "tier",
    "estimated_monthly_orders",
    "estimated_sku_count",
    "estimated_monthly_revenue_eur",
    "contact_full_name",
    "contact_role",
    "contact_email",
    "contact_phone",
    "contact_linkedin_url",
    "notes",
    "unlocked_at",
)


class TenantListConflictError(ValueError):
    pass


def _matches_post_hydration_filters(
    item: SaasShopRead,
    *,
    tier: str | None = None,
    lead_type: str | None = None,
    sku_filter: str | None = None,
    min_monthly_revenue_eur: float | None = None,
    monthly_order_range: str | None = None,
    qualified_only: bool = False,
) -> bool:
    bd = item.tenant_profile.icp_breakdown or {}
    fs = item.fulfillment_signals or {}

    if tier:
        item_tier = str(bd.get("tier") or "")
        if item_tier != tier:
            return False

    if qualified_only:
        if not bool(bd.get("is_qualified_lead")):
            return False

    if lead_type:
        if str(bd.get("lead_type") or "unknown") != lead_type:
            return False

    if monthly_order_range:
        if str(fs.get("monthly_order_range") or "unknown") != monthly_order_range:
            return False

    if sku_filter:
        sku_val = fs.get("estimated_sku_count")
        if sku_filter == "unknown":
            if sku_val is not None:
                return False
        elif sku_val is None:
            return False
        else:
            sku_int = int(sku_val)
            if sku_filter == "ideal_20_500" and not (20 <= sku_int <= 500):
                return False
            if sku_filter == "under_20" and not (sku_int < 20):
                return False
            if sku_filter == "over_500" and not (sku_int > 500):
                return False

    if min_monthly_revenue_eur is not None and min_monthly_revenue_eur > 0:
        rev = bd.get("estimated_monthly_revenue_eur")
        if rev is None or float(rev) < min_monthly_revenue_eur:
            return False

    return True


def _sort_hydrated_shops(items: list[SaasShopRead], sort_by: str) -> list[SaasShopRead]:
    def _num(v: object, default: float = -1.0) -> float:
        if v is None:
            return default
        try:
            return float(v)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return default

    if sort_by == "score_asc":
        return sorted(items, key=lambda x: _num(x.tenant_profile.icp_score, 9999.0))
    if sort_by == "revenue_desc":
        return sorted(
            items,
            key=lambda x: (
                _num((x.tenant_profile.icp_breakdown or {}).get("estimated_monthly_revenue_eur")),
                _num(x.tenant_profile.icp_score),
            ),
            reverse=True,
        )
    if sort_by == "revenue_asc":
        return sorted(
            items,
            key=lambda x: _num(
                (x.tenant_profile.icp_breakdown or {}).get("estimated_monthly_revenue_eur"),
                999999999.0,
            ),
        )
    if sort_by == "orders_desc":
        return sorted(
            items,
            key=lambda x: _num((x.fulfillment_signals or {}).get("estimated_monthly_orders")),
            reverse=True,
        )
    if sort_by == "orders_asc":
        return sorted(
            items,
            key=lambda x: _num(
                (x.fulfillment_signals or {}).get("estimated_monthly_orders"), 999999999.0
            ),
        )
    if sort_by == "skus_desc":
        return sorted(
            items,
            key=lambda x: _num((x.fulfillment_signals or {}).get("estimated_sku_count")),
            reverse=True,
        )
    if sort_by == "skus_asc":
        return sorted(
            items,
            key=lambda x: _num(
                (x.fulfillment_signals or {}).get("estimated_sku_count"), 999999999.0
            ),
        )
    if sort_by == "traffic_desc":
        return sorted(
            items,
            key=lambda x: _num(x.traffic_estimate),
            reverse=True,
        )
    if sort_by == "name_asc":
        return sorted(items, key=lambda x: (x.company_name or x.domain).lower())

    # Default: score_desc
    return sorted(
        items,
        key=lambda x: (
            _num(x.tenant_profile.icp_score),
            _num(x.traffic_estimate),
        ),
        reverse=True,
    )


class TenantShopService:
    """
    Kombiniert globale Shop-/Kontakt-Caches mit dem RLS-isolierten Mandanten-Overlay
    (tenant_shop_profiles, tenant_lists), wendet PII-Maskierung (***) an (bzw. vollen
    Admin-Zugriff für System-Administratoren unter Wahrung globaler DSGVO-Opt-outs)
    und berechnet Live-ICP-Scores & Wirtschaftlichkeit (€/Mon.) pro Mandant.
    """

    def __init__(self, db: Session) -> None:
        self._db = db

    def hydrate_shops_for_tenant(
        self,
        *,
        tenant_id: uuid.UUID,
        plan_tier: str,
        shops: list[GlobalShop],
        is_system_admin: bool = False,
    ) -> list[SaasShopRead]:
        if not shops:
            return []
        shop_ids = [s.id for s in shops]

        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            tenant = self._db.get(Tenant, tenant_id)
            icp_weights = (tenant.icp_weights if tenant is not None else None) or {}
            effective_admin = bool(
                is_system_admin or (tenant is not None and tenant.is_system_admin)
            )
            cfg = IcpProfileConfig.model_validate(icp_weights)

            active_contacts = (
                self._db.execute(
                    select(GlobalContact)
                    .where(
                        GlobalContact.shop_id.in_(shop_ids),
                        GlobalContact.is_opted_out.is_(False),
                    )
                    .order_by(GlobalContact.created_at.asc())
                )
                .scalars()
                .all()
            )
            contacts_by_shop: dict[uuid.UUID, list[GlobalContact]] = defaultdict(list)
            for c in active_contacts:
                contacts_by_shop[c.shop_id].append(c)

            profiles = (
                self._db.execute(
                    select(TenantShopProfile).where(
                        TenantShopProfile.tenant_id == tenant_id,
                        TenantShopProfile.shop_id.in_(shop_ids),
                    )
                )
                .scalars()
                .all()
            )
            profile_by_shop = {p.shop_id: p for p in profiles}

            results: list[SaasShopRead] = []
            for shop in shops:
                prof = profile_by_shop.get(shop.id)
                shop_contacts = contacts_by_shop.get(shop.id, [])
                computed_score = None
                computed_bd: dict | None = None

                if prof is None or prof.icp_score is None or not prof.icp_breakdown:
                    res, bd = evaluate_shop_and_breakdown_for_tenant(
                        shop=shop,
                        active_contacts=shop_contacts,
                        icp_weights=icp_weights,
                        is_blacklisted=bool(prof.is_blacklisted) if prof else False,
                    )
                    computed_score = res.total_score
                    computed_bd = bd
                elif "estimated_monthly_revenue_eur" not in (prof.icp_breakdown or {}):
                    rev = compute_revenue_for_global_shop(shop, cfg)
                    enriched_bd = dict(prof.icp_breakdown or {})
                    enriched_bd["estimated_monthly_parcels"] = rev.estimated_monthly_parcels
                    enriched_bd["estimated_monthly_revenue_eur"] = (
                        float(rev.estimated_monthly_revenue_eur)
                        if rev.estimated_monthly_revenue_eur is not None
                        else None
                    )
                    enriched_bd["revenue_potential_score"] = float(rev.revenue_potential_score)
                    enriched_bd["revenue_calculation_breakdown"] = dict(rev.breakdown)
                    prof_copy_bd = enriched_bd
                    computed_bd = prof_copy_bd

                item = serialize_shop_for_tenant(
                    shop,
                    active_contacts=shop_contacts,
                    profile=prof,
                    plan_tier=plan_tier,
                    is_system_admin=effective_admin,
                    computed_icp_score=computed_score,
                    computed_icp_breakdown=computed_bd,
                )
                if computed_bd is not None and prof is not None and prof.icp_breakdown:
                    if "estimated_monthly_revenue_eur" not in prof.icp_breakdown:
                        item.tenant_profile.icp_breakdown = computed_bd
                results.append(item)

            return results
        finally:
            clear_session_rls_context(self._db)

    def get_shop_for_tenant(
        self,
        *,
        tenant_id: uuid.UUID,
        plan_tier: str,
        shop_id: uuid.UUID,
        is_system_admin: bool = False,
    ) -> SaasShopRead:
        shop = self._db.get(GlobalShop, shop_id)
        if shop is None:
            raise LookupError(f"Shop {shop_id} nicht gefunden.")
        return self.hydrate_shops_for_tenant(
            tenant_id=tenant_id,
            plan_tier=plan_tier,
            shops=[shop],
            is_system_admin=is_system_admin,
        )[0]

    def list_shops_for_tenant(
        self,
        *,
        tenant_id: uuid.UUID,
        plan_tier: str,
        is_system_admin: bool = False,
        search: str | None = None,
        country_code: str | None = None,
        shop_system: str | None = None,
        ecommerce_only: bool = False,
        min_traffic: int | None = None,
        unlocked_only: bool = False,
        exclude_blacklisted: bool = False,
        list_id: uuid.UUID | None = None,
        tier: str | None = None,
        lead_type: str | None = None,
        sku_filter: str | None = None,
        min_monthly_revenue_eur: float | None = None,
        monthly_order_range: str | None = None,
        qualified_only: bool = False,
        sort_by: str = "score_desc",
        limit: int = 50,
        offset: int = 0,
    ) -> SaasShopListResponse:
        needs_post_filter = any(
            [
                bool(tier),
                bool(lead_type),
                bool(sku_filter),
                min_monthly_revenue_eur is not None and min_monthly_revenue_eur > 0,
                bool(monthly_order_range),
                qualified_only,
                sort_by != "score_desc",
            ]
        )

        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            stmt = select(GlobalShop).outerjoin(
                TenantShopProfile,
                (TenantShopProfile.shop_id == GlobalShop.id)
                & (TenantShopProfile.tenant_id == tenant_id),
            )
            count_stmt = select(func.count(GlobalShop.id)).outerjoin(
                TenantShopProfile,
                (TenantShopProfile.shop_id == GlobalShop.id)
                & (TenantShopProfile.tenant_id == tenant_id),
            )

            if list_id is not None:
                stmt = stmt.join(
                    TenantListItem,
                    (TenantListItem.profile_id == TenantShopProfile.id)
                    & (TenantListItem.list_id == list_id),
                )
                count_stmt = count_stmt.join(
                    TenantListItem,
                    (TenantListItem.profile_id == TenantShopProfile.id)
                    & (TenantListItem.list_id == list_id),
                )

            filters = []
            if search and search.strip():
                term = f"%{search.strip()}%"
                filters.append(
                    or_(
                        GlobalShop.domain.ilike(term),
                        GlobalShop.company_name.ilike(term),
                        GlobalShop.city.ilike(term),
                        GlobalShop.postal_code.ilike(term),
                        GlobalShop.shop_system.ilike(term),
                    )
                )
            if country_code and country_code.strip():
                filters.append(GlobalShop.country_code == country_code.strip().upper())
            if shop_system and shop_system.strip():
                filters.append(GlobalShop.shop_system == shop_system.strip().lower())
            if ecommerce_only:
                filters.append(GlobalShop.is_ecommerce_shop.is_(True))
            if min_traffic is not None:
                filters.append(GlobalShop.traffic_estimate >= min_traffic)
            if unlocked_only:
                filters.append(TenantShopProfile.is_unlocked.is_(True))
            if exclude_blacklisted:
                filters.append(
                    or_(
                        TenantShopProfile.id.is_(None),
                        TenantShopProfile.is_blacklisted.is_(False),
                    )
                )

            if filters:
                stmt = stmt.where(*filters)
                count_stmt = count_stmt.where(*filters)

            ordered_stmt = stmt.order_by(
                TenantShopProfile.icp_score.desc().nullslast(),
                GlobalShop.traffic_estimate.desc().nullslast(),
                GlobalShop.updated_at.desc(),
            )

            if not needs_post_filter:
                total = int(self._db.execute(count_stmt).scalar_one())
                shops = list(
                    self._db.execute(
                        ordered_stmt.limit(limit).offset(offset) if limit > 0 else ordered_stmt
                    )
                    .scalars()
                    .all()
                )
            else:
                shops = list(self._db.execute(ordered_stmt.limit(2000)).scalars().all())
                total = len(shops)
        finally:
            clear_session_rls_context(self._db)

        items = self.hydrate_shops_for_tenant(
            tenant_id=tenant_id,
            plan_tier=plan_tier,
            shops=shops,
            is_system_admin=is_system_admin,
        )

        if needs_post_filter:
            filtered = [
                it
                for it in items
                if _matches_post_hydration_filters(
                    it,
                    tier=tier,
                    lead_type=lead_type,
                    sku_filter=sku_filter,
                    min_monthly_revenue_eur=min_monthly_revenue_eur,
                    monthly_order_range=monthly_order_range,
                    qualified_only=qualified_only,
                )
            ]
            sorted_items = _sort_hydrated_shops(filtered, sort_by)
            total = len(sorted_items)
            if limit > 0:
                items = sorted_items[offset : offset + limit]
            else:
                items = sorted_items
        else:
            items = _sort_hydrated_shops(items, sort_by)

        return SaasShopListResponse(
            items=items,
            total=total,
            limit=limit,
            offset=offset,
        )

    def get_tenant_overview(
        self,
        *,
        tenant_id: uuid.UUID,
        plan_tier: str,
        is_system_admin: bool = False,
    ) -> SaasOverviewResponse:
        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            shops = list(self._db.execute(select(GlobalShop)).scalars().all())
            shops_total = len(shops)
            shops_crawled = sum(1 for s in shops if s.crawler_fetched_at is not None)
            shops_unanalyzed = max(0, shops_total - shops_crawled)
            shops_detected = sum(1 for s in shops if s.is_ecommerce_shop)

            plat_counts: dict[str, int] = defaultdict(int)
            for s in shops:
                if s.shop_system:
                    plat_counts[s.shop_system] += 1
            top_platforms = [
                SaasPlatformCount(platform=p, count=c)
                for p, c in sorted(plat_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:8]
            ]

            profiles = list(
                self._db.execute(
                    select(TenantShopProfile).where(TenantShopProfile.tenant_id == tenant_id)
                )
                .scalars()
                .all()
            )
            shops_unlocked = sum(1 for p in profiles if p.is_unlocked)
            shops_blacklisted = sum(1 for p in profiles if p.is_blacklisted)
            leads_scored = sum(1 for p in profiles if p.icp_score is not None)

            cache_count = 0
            total_cost = Decimal("0.0000")
            if is_system_admin:
                cache_count = int(
                    self._db.execute(select(func.count(GlobalSearchCache.id))).scalar_one()
                )
                raw_cost = self._db.execute(
                    select(func.coalesce(func.sum(GlobalSearchCache.request_cost_usd), 0))
                ).scalar_one()
                total_cost = Decimal(str(raw_cost)).quantize(
                    Decimal("0.0001"), rounding=ROUND_HALF_UP
                )
        finally:
            clear_session_rls_context(self._db)

        # Tier-Verteilung (Live über Mandanten-Gewichte inkl. Overlay)
        hydrated = self.hydrate_shops_for_tenant(
            tenant_id=tenant_id,
            plan_tier=plan_tier,
            shops=shops[:1000],
            is_system_admin=is_system_admin,
        )
        tiers: dict[str, int] = {"A": 0, "B": 0, "C": 0, "D": 0, "disqualified": 0}
        qualified_total = 0
        for item in hydrated:
            if item.tenant_profile.is_blacklisted:
                tiers["disqualified"] += 1
                continue
            bd = item.tenant_profile.icp_breakdown or {}
            t_val = str(bd.get("tier") or "D")
            if t_val in tiers:
                tiers[t_val] += 1
            else:
                tiers["D"] += 1
            if bd.get("is_qualified_lead"):
                qualified_total += 1

        cpql: Decimal | None = None
        if is_system_admin and qualified_total > 0 and total_cost > Decimal("0.0000"):
            cpql = (total_cost / Decimal(qualified_total)).quantize(
                Decimal("0.0001"), rounding=ROUND_HALF_UP
            )

        return SaasOverviewResponse(
            shops_total=shops_total,
            shops_crawled=shops_crawled,
            shops_unanalyzed=shops_unanalyzed,
            shops_detected=shops_detected,
            shops_unlocked=shops_unlocked,
            shops_blacklisted=shops_blacklisted,
            qualified_leads_total=qualified_total,
            leads_scored=max(leads_scored, len(hydrated)),
            leads_by_tier=tiers,
            top_platforms=top_platforms,
            dataforseo_connected=bool(
                settings.dataforseo_login and settings.dataforseo_password
            ),
            search_cache_entries_total=cache_count,
            discovery_total_cost_usd=total_cost,
            cost_per_qualified_lead=cpql,
        )

    def update_shop_overlay(
        self,
        *,
        tenant_id: uuid.UUID,
        plan_tier: str,
        shop_id: uuid.UUID,
        payload: SaasShopOverlayUpdateRequest,
        is_system_admin: bool = False,
    ) -> SaasShopRead:
        shop = self._db.get(GlobalShop, shop_id)
        if shop is None:
            raise LookupError(f"Shop {shop_id} nicht gefunden.")

        now = datetime.now(timezone.utc)
        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            profile = self._db.execute(
                select(TenantShopProfile).where(
                    TenantShopProfile.tenant_id == tenant_id,
                    TenantShopProfile.shop_id == shop_id,
                )
            ).scalar_one_or_none()

            if profile is None:
                profile = TenantShopProfile(
                    tenant_id=tenant_id,
                    shop_id=shop_id,
                    notes=(payload.notes.strip() or None) if payload.notes is not None else None,
                    is_blacklisted=bool(payload.is_blacklisted)
                    if payload.is_blacklisted is not None
                    else False,
                    is_unlocked=False,
                    created_at=now,
                    updated_at=now,
                )
                self._db.add(profile)
            else:
                if payload.notes is not None:
                    profile.notes = payload.notes.strip() or None
                if payload.is_blacklisted is not None:
                    profile.is_blacklisted = payload.is_blacklisted
                profile.updated_at = now

            self._db.commit()
        finally:
            clear_session_rls_context(self._db)

        return self.get_shop_for_tenant(
            tenant_id=tenant_id,
            plan_tier=plan_tier,
            shop_id=shop_id,
            is_system_admin=is_system_admin,
        )

    def export_unlocked_shops_csv(
        self,
        *,
        tenant_id: uuid.UUID,
        plan_tier: str,
        is_system_admin: bool = False,
        unlocked_only: bool = True,
        search: str | None = None,
        shop_system: str | None = None,
        tier: str | None = None,
        qualified_only: bool = False,
        delimiter: Literal[",", ";"] = ",",
        limit: int = 2000,
    ) -> str:
        if plan_tier == "free" and not is_system_admin:
            raise PlanFeatureForbiddenError(
                "CSV-Exporte sind erst ab dem Pro-Plan verfügbar."
            )

        effective_unlocked_only = True if not is_system_admin else unlocked_only
        listed = self.list_shops_for_tenant(
            tenant_id=tenant_id,
            plan_tier=plan_tier,
            is_system_admin=is_system_admin,
            search=search,
            shop_system=shop_system,
            tier=tier,
            qualified_only=qualified_only,
            unlocked_only=effective_unlocked_only,
            exclude_blacklisted=True,
            limit=limit,
            offset=0,
        )

        buf = io.StringIO()
        writer = csv.writer(
            buf,
            delimiter=delimiter,
            quoting=csv.QUOTE_MINIMAL,
            lineterminator="\n",
        )
        writer.writerow(SAAS_CSV_EXPORT_COLUMNS)

        for item in listed.items:
            primary = item.contacts[0] if (item.contacts and not item.contacts_masked) else None
            bd = item.tenant_profile.icp_breakdown or {}
            fs = item.fulfillment_signals or {}
            rev_val = bd.get("estimated_monthly_revenue_eur")
            writer.writerow(
                [
                    item.domain,
                    item.canonical_url or "",
                    item.company_name or "",
                    item.legal_form or "",
                    item.vat_id or "",
                    item.country_code or "",
                    item.postal_code or "",
                    item.city or "",
                    item.shop_system or "",
                    str(item.traffic_estimate) if item.traffic_estimate is not None else "",
                    f"{item.tenant_profile.icp_score:.2f}"
                    if item.tenant_profile.icp_score is not None
                    else "",
                    str(bd.get("tier") or ""),
                    str(fs.get("estimated_monthly_orders") or ""),
                    str(fs.get("estimated_sku_count") or ""),
                    f"{float(rev_val):.2f}" if rev_val is not None else "",
                    (primary.full_name or "") if primary else "",
                    (primary.role or "") if primary else "",
                    (primary.email or "") if primary else "",
                    (primary.phone or "") if primary else "",
                    (primary.linkedin_url or "") if primary else "",
                    item.tenant_profile.notes or "",
                    item.tenant_profile.unlocked_at.isoformat()
                    if item.tenant_profile.unlocked_at
                    else "",
                ]
            )

        return buf.getvalue()

    # --- Mandanten-Listen (tenant_lists & tenant_list_items) ---

    def create_list(
        self,
        *,
        tenant_id: uuid.UUID,
        name: str,
    ) -> TenantListRead:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("Listenname darf nicht leer sein.")

        now = datetime.now(timezone.utc)
        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            row = TenantList(
                tenant_id=tenant_id,
                name=clean_name,
                created_at=now,
            )
            self._db.add(row)
            try:
                self._db.commit()
            except IntegrityError as exc:
                self._db.rollback()
                raise TenantListConflictError(
                    f"Eine Liste mit dem Namen '{clean_name}' existiert bereits."
                ) from exc
            self._db.refresh(row)
            return TenantListRead(
                id=row.id,
                name=row.name,
                items_count=0,
                created_at=row.created_at,
            )
        finally:
            clear_session_rls_context(self._db)

    def list_lists(self, *, tenant_id: uuid.UUID) -> list[TenantListRead]:
        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            rows = self._db.execute(
                select(TenantList, func.count(TenantListItem.profile_id))
                .outerjoin(TenantListItem, TenantListItem.list_id == TenantList.id)
                .where(TenantList.tenant_id == tenant_id)
                .group_by(TenantList.id)
                .order_by(TenantList.created_at.desc())
            ).all()
            return [
                TenantListRead(
                    id=tl.id,
                    name=tl.name,
                    items_count=int(cnt or 0),
                    created_at=tl.created_at,
                )
                for tl, cnt in rows
            ]
        finally:
            clear_session_rls_context(self._db)

    def add_shop_to_list(
        self,
        *,
        tenant_id: uuid.UUID,
        plan_tier: str,
        list_id: uuid.UUID,
        shop_id: uuid.UUID,
        is_system_admin: bool = False,
    ) -> TenantListDetailRead:
        shop = self._db.get(GlobalShop, shop_id)
        if shop is None:
            raise LookupError(f"Shop {shop_id} nicht gefunden.")

        now = datetime.now(timezone.utc)
        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            tl = self._db.execute(
                select(TenantList).where(
                    TenantList.id == list_id,
                    TenantList.tenant_id == tenant_id,
                )
            ).scalar_one_or_none()
            if tl is None:
                raise LookupError(f"Liste {list_id} nicht gefunden.")

            prof = self._db.execute(
                select(TenantShopProfile).where(
                    TenantShopProfile.tenant_id == tenant_id,
                    TenantShopProfile.shop_id == shop_id,
                )
            ).scalar_one_or_none()
            if prof is None:
                prof = TenantShopProfile(
                    tenant_id=tenant_id,
                    shop_id=shop_id,
                    is_unlocked=False,
                    is_blacklisted=False,
                    created_at=now,
                    updated_at=now,
                )
                self._db.add(prof)
                self._db.flush()

            existing_item = self._db.execute(
                select(TenantListItem).where(
                    TenantListItem.list_id == list_id,
                    TenantListItem.profile_id == prof.id,
                )
            ).scalar_one_or_none()
            if existing_item is None:
                self._db.add(
                    TenantListItem(
                        list_id=list_id,
                        profile_id=prof.id,
                        added_at=now,
                    )
                )
            self._db.commit()
        finally:
            clear_session_rls_context(self._db)

        return self.get_list_detail(
            tenant_id=tenant_id,
            plan_tier=plan_tier,
            list_id=list_id,
            is_system_admin=is_system_admin,
        )

    def get_list_detail(
        self,
        *,
        tenant_id: uuid.UUID,
        plan_tier: str,
        list_id: uuid.UUID,
        is_system_admin: bool = False,
    ) -> TenantListDetailRead:
        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            tl = self._db.execute(
                select(TenantList).where(
                    TenantList.id == list_id,
                    TenantList.tenant_id == tenant_id,
                )
            ).scalar_one_or_none()
            if tl is None:
                raise LookupError(f"Liste {list_id} nicht gefunden.")
            list_id_val = tl.id
            list_name = tl.name
            list_created = tl.created_at

            shops = list(
                self._db.execute(
                    select(GlobalShop)
                    .join(TenantShopProfile, TenantShopProfile.shop_id == GlobalShop.id)
                    .join(TenantListItem, TenantListItem.profile_id == TenantShopProfile.id)
                    .where(
                        TenantListItem.list_id == list_id,
                        TenantShopProfile.tenant_id == tenant_id,
                    )
                    .order_by(TenantListItem.added_at.desc())
                )
                .scalars()
                .all()
            )
        finally:
            clear_session_rls_context(self._db)

        return TenantListDetailRead(
            id=list_id_val,
            name=list_name,
            created_at=list_created,
            shops=self.hydrate_shops_for_tenant(
                tenant_id=tenant_id,
                plan_tier=plan_tier,
                shops=shops,
                is_system_admin=is_system_admin,
            ),
        )

    def remove_shop_from_list(
        self,
        *,
        tenant_id: uuid.UUID,
        list_id: uuid.UUID,
        shop_id: uuid.UUID,
    ) -> None:
        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            tl = self._db.execute(
                select(TenantList).where(
                    TenantList.id == list_id,
                    TenantList.tenant_id == tenant_id,
                )
            ).scalar_one_or_none()
            if tl is None:
                raise LookupError(f"Liste {list_id} nicht gefunden.")

            prof = self._db.execute(
                select(TenantShopProfile).where(
                    TenantShopProfile.tenant_id == tenant_id,
                    TenantShopProfile.shop_id == shop_id,
                )
            ).scalar_one_or_none()
            if prof is not None:
                self._db.execute(
                    delete(TenantListItem).where(
                        TenantListItem.list_id == list_id,
                        TenantListItem.profile_id == prof.id,
                    )
                )
                self._db.commit()
        finally:
            clear_session_rls_context(self._db)

    def delete_list(
        self,
        *,
        tenant_id: uuid.UUID,
        list_id: uuid.UUID,
    ) -> None:
        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            tl = self._db.execute(
                select(TenantList).where(
                    TenantList.id == list_id,
                    TenantList.tenant_id == tenant_id,
                )
            ).scalar_one_or_none()
            if tl is None:
                raise LookupError(f"Liste {list_id} nicht gefunden.")
            self._db.delete(tl)
            self._db.commit()
        finally:
            clear_session_rls_context(self._db)
