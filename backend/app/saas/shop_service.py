from collections import defaultdict
import csv
from datetime import datetime, timezone
import io
from typing import Literal
import uuid

from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models.saas_models import (
    GlobalContact,
    GlobalShop,
    TenantList,
    TenantListItem,
    TenantShopProfile,
)
from app.db.rls import bind_session_rls_context, clear_session_rls_context
from app.dtos.saas import (
    SaasShopListResponse,
    SaasShopOverlayUpdateRequest,
    SaasShopRead,
    TenantListDetailRead,
    TenantListRead,
)
from app.saas.masking import serialize_shop_for_tenant
from app.saas.scoring_service import PlanFeatureForbiddenError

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


class TenantShopService:
    """
    Kombiniert globale Shop-/Kontakt-Caches mit dem RLS-isolierten Mandanten-Overlay
    (tenant_shop_profiles, tenant_lists), wendet PII-Maskierung (***) an und stellt
    sicher, dass CSV-Exporte ausschließlich freigeschaltete Shops ohne Opt-outs ausgeben.
    """

    def __init__(self, db: Session) -> None:
        self._db = db

    def hydrate_shops_for_tenant(
        self,
        *,
        tenant_id: uuid.UUID,
        plan_tier: str,
        shops: list[GlobalShop],
    ) -> list[SaasShopRead]:
        if not shops:
            return []
        shop_ids = [s.id for s in shops]

        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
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

            return [
                serialize_shop_for_tenant(
                    shop,
                    active_contacts=contacts_by_shop.get(shop.id, []),
                    profile=profile_by_shop.get(shop.id),
                    plan_tier=plan_tier,
                )
                for shop in shops
            ]
        finally:
            clear_session_rls_context(self._db)

    def get_shop_for_tenant(
        self,
        *,
        tenant_id: uuid.UUID,
        plan_tier: str,
        shop_id: uuid.UUID,
    ) -> SaasShopRead:
        shop = self._db.get(GlobalShop, shop_id)
        if shop is None:
            raise LookupError(f"Shop {shop_id} nicht gefunden.")
        return self.hydrate_shops_for_tenant(
            tenant_id=tenant_id,
            plan_tier=plan_tier,
            shops=[shop],
        )[0]

    def list_shops_for_tenant(
        self,
        *,
        tenant_id: uuid.UUID,
        plan_tier: str,
        search: str | None = None,
        country_code: str | None = None,
        shop_system: str | None = None,
        ecommerce_only: bool = False,
        min_traffic: int | None = None,
        unlocked_only: bool = False,
        exclude_blacklisted: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> SaasShopListResponse:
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

            filters = []
            if search and search.strip():
                term = f"%{search.strip()}%"
                filters.append(
                    or_(
                        GlobalShop.domain.ilike(term),
                        GlobalShop.company_name.ilike(term),
                        GlobalShop.city.ilike(term),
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

            total = int(self._db.execute(count_stmt).scalar_one())
            shops = list(
                self._db.execute(
                    stmt.order_by(
                        TenantShopProfile.icp_score.desc().nullslast(),
                        GlobalShop.traffic_estimate.desc().nullslast(),
                        GlobalShop.updated_at.desc(),
                    )
                    .limit(limit)
                    .offset(offset)
                )
                .scalars()
                .all()
            )
        finally:
            clear_session_rls_context(self._db)

        items = self.hydrate_shops_for_tenant(
            tenant_id=tenant_id,
            plan_tier=plan_tier,
            shops=shops,
        )
        return SaasShopListResponse(
            items=items,
            total=total,
            limit=limit,
            offset=offset,
        )

    def update_shop_overlay(
        self,
        *,
        tenant_id: uuid.UUID,
        plan_tier: str,
        shop_id: uuid.UUID,
        payload: SaasShopOverlayUpdateRequest,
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
        )

    def export_unlocked_shops_csv(
        self,
        *,
        tenant_id: uuid.UUID,
        plan_tier: str,
        delimiter: Literal[",", ";"] = ",",
        limit: int = 2000,
    ) -> str:
        if plan_tier == "free":
            raise PlanFeatureForbiddenError(
                "CSV-Exporte sind erst ab dem Pro-Plan verfügbar."
            )

        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            rows = self._db.execute(
                select(GlobalShop, TenantShopProfile)
                .join(
                    TenantShopProfile,
                    (TenantShopProfile.shop_id == GlobalShop.id)
                    & (TenantShopProfile.tenant_id == tenant_id),
                )
                .where(
                    TenantShopProfile.is_unlocked.is_(True),
                    TenantShopProfile.is_blacklisted.is_(False),
                )
                .order_by(
                    TenantShopProfile.unlocked_at.desc().nullslast(),
                    GlobalShop.domain.asc(),
                )
                .limit(limit)
            ).all()

            shop_ids = [s.id for s, _ in rows]
            contacts_by_shop: dict[uuid.UUID, list[GlobalContact]] = defaultdict(list)
            if shop_ids:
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
                for c in active_contacts:
                    contacts_by_shop[c.shop_id].append(c)

            buf = io.StringIO()
            writer = csv.writer(
                buf,
                delimiter=delimiter,
                quoting=csv.QUOTE_MINIMAL,
                lineterminator="\n",
            )
            writer.writerow(SAAS_CSV_EXPORT_COLUMNS)

            for shop, prof in rows:
                shop_contacts = contacts_by_shop.get(shop.id, [])
                primary = shop_contacts[0] if shop_contacts else None
                writer.writerow(
                    [
                        shop.domain,
                        shop.canonical_url or "",
                        shop.company_name or "",
                        shop.legal_form or "",
                        shop.vat_id or "",
                        shop.country_code or "",
                        shop.postal_code or "",
                        shop.city or "",
                        shop.shop_system or "",
                        str(shop.traffic_estimate) if shop.traffic_estimate is not None else "",
                        f"{prof.icp_score:.2f}" if prof.icp_score is not None else "",
                        (primary.full_name or "") if primary else "",
                        (primary.role or "") if primary else "",
                        (primary.email or "") if primary else "",
                        (primary.phone or "") if primary else "",
                        (primary.linkedin_url or "") if primary else "",
                        prof.notes or "",
                        prof.unlocked_at.isoformat() if prof.unlocked_at else "",
                    ]
                )

            return buf.getvalue()
        finally:
            clear_session_rls_context(self._db)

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
        )

    def get_list_detail(
        self,
        *,
        tenant_id: uuid.UUID,
        plan_tier: str,
        list_id: uuid.UUID,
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
