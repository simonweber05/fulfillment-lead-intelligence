from dataclasses import dataclass
from datetime import datetime, timezone
import logging
import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.models.saas_models import (
    CREDIT_LEDGER_REASONS,
    CreditLedgerEntry,
    GlobalContact,
    GlobalShop,
    Tenant,
    TenantShopProfile,
)
from app.db.rls import bind_session_rls_context, clear_session_rls_context
from app.discovery.traffic_estimation import (
    DataForSEOBulkTrafficAdapter,
    NoopTrafficEstimationProvider,
    TrafficEstimationProvider,
)
from app.saas.domain_utils import DEFAULT_CACHE_TTL_DAYS, is_timestamp_fresh
from app.saas.scoring_service import (
    PlanFeatureForbiddenError,
    evaluate_shop_and_breakdown_for_tenant,
)
from app.workers.queue import RedisJobQueue

logger = logging.getLogger("fli.saas.credits")


class InsufficientCreditsError(ValueError):
    def __init__(self, *, available: int, required: int) -> None:
        self.available = available
        self.required = required
        super().__init__(
            f"Nicht genügend Credits verfügbar ({available} vorhanden, {required} benötigt)."
        )


class ShopUnlockBlockedError(ValueError):
    """Wird ausgelöst, wenn ein Shop nicht freigeschaltet werden kann (z. B. DSGVO-Opt-out oder Blacklist)."""


@dataclass(frozen=True)
class UnlockShopResult:
    tenant_id: uuid.UUID
    shop_id: uuid.UUID
    profile_id: uuid.UUID
    already_unlocked: bool
    credits_charged: int
    remaining_credits: int
    traffic_enrichment_triggered: bool


@dataclass(frozen=True)
class CreditGrantResult:
    entry_id: uuid.UUID
    tenant_id: uuid.UUID
    amount: int
    new_balance: int
    already_processed: bool


def build_platform_traffic_provider() -> TrafficEstimationProvider:
    if settings.dataforseo_login and settings.dataforseo_password:
        return DataForSEOBulkTrafficAdapter(
            login=settings.dataforseo_login,
            password=settings.dataforseo_password,
            base_url=settings.dataforseo_base_url,
        )
    return NoopTrafficEstimationProvider()


class CreditLedgerService:
    """
    Atomarer Credit- & Shop-Unlock-Service:
    - Serialisiert parallele Unlocks pro Mandant via SELECT ... FOR UPDATE auf tenants.
    - Idempotente Freischaltung: Bereits freigeschaltete Shops kosten dauerhaft 0 Credits.
    - DSGVO-Fairness: Verhindert Credit-Abzug, wenn alle Kontakte eines Shops widersprochen haben.
    - Löst optional beim Unlock gezielt DataForSEO Labs Bulk Traffic Estimation aus.
    """

    def __init__(
        self,
        db: Session,
        *,
        traffic_provider: TrafficEstimationProvider | None = None,
        job_queue: RedisJobQueue | None = None,
        traffic_ttl_days: int = DEFAULT_CACHE_TTL_DAYS,
    ) -> None:
        self._db = db
        self._traffic_provider = traffic_provider
        self._queue = job_queue
        self._traffic_ttl_days = traffic_ttl_days

    def get_balance(self, tenant_id: uuid.UUID) -> int:
        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            tenant = self._db.get(Tenant, tenant_id)
            if tenant is None:
                raise LookupError(f"Tenant {tenant_id} nicht gefunden.")
            return tenant.credit_balance
        finally:
            clear_session_rls_context(self._db)

    def list_ledger_entries(
        self,
        tenant_id: uuid.UUID,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> list[CreditLedgerEntry]:
        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            return list(
                self._db.execute(
                    select(CreditLedgerEntry)
                    .where(CreditLedgerEntry.tenant_id == tenant_id)
                    .order_by(CreditLedgerEntry.created_at.desc())
                    .limit(limit)
                    .offset(offset)
                )
                .scalars()
                .all()
            )
        finally:
            clear_session_rls_context(self._db)

    def grant_credits(
        self,
        *,
        tenant_id: uuid.UUID,
        amount: int,
        reason: str = "manual_grant",
        external_payment_id: str | None = None,
        note: str | None = None,
        created_by_user_id: uuid.UUID | None = None,
    ) -> CreditGrantResult:
        if amount == 0:
            raise ValueError("Credit-Betrag darf nicht 0 sein.")
        if reason not in CREDIT_LEDGER_REASONS or reason == "unlock_shop":
            raise ValueError(f"Ungültiger Gutschrifts-Grund '{reason}'.")

        clean_ext_id = (external_payment_id or "").strip() or None
        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            tenant = self._db.execute(
                select(Tenant).where(Tenant.id == tenant_id).with_for_update()
            ).scalar_one_or_none()
            if tenant is None:
                raise LookupError(f"Tenant {tenant_id} nicht gefunden.")

            if clean_ext_id is not None:
                existing = self._db.execute(
                    select(CreditLedgerEntry).where(
                        CreditLedgerEntry.tenant_id == tenant_id,
                        CreditLedgerEntry.external_payment_id == clean_ext_id,
                    )
                ).scalar_one_or_none()
                if existing is not None:
                    return CreditGrantResult(
                        entry_id=existing.id,
                        tenant_id=tenant_id,
                        amount=existing.amount,
                        new_balance=tenant.credit_balance,
                        already_processed=True,
                    )

            if tenant.credit_balance + amount < 0:
                raise InsufficientCreditsError(
                    available=tenant.credit_balance,
                    required=abs(amount),
                )

            entry = CreditLedgerEntry(
                tenant_id=tenant_id,
                amount=amount,
                reason=reason,
                external_payment_id=clean_ext_id,
                note=note,
                created_by_user_id=created_by_user_id,
                created_at=datetime.now(timezone.utc),
            )
            self._db.add(entry)
            self._db.commit()
            self._db.refresh(tenant)
            return CreditGrantResult(
                entry_id=entry.id,
                tenant_id=tenant_id,
                amount=amount,
                new_balance=tenant.credit_balance,
                already_processed=False,
            )
        finally:
            clear_session_rls_context(self._db)

    async def unlock_shop(
        self,
        *,
        tenant_id: uuid.UUID,
        shop_id: uuid.UUID,
        user_id: uuid.UUID | None = None,
        credit_cost: int = 1,
        trigger_traffic_enrichment: bool = True,
    ) -> UnlockShopResult:
        if credit_cost <= 0:
            raise ValueError("credit_cost muss >= 1 sein.")

        now = datetime.now(timezone.utc)
        needs_traffic = False

        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            # 1. Per-Tenant Row-Lock serialisiert alle parallelen Unlocks desselben Mandanten
            tenant = self._db.execute(
                select(Tenant).where(Tenant.id == tenant_id).with_for_update()
            ).scalar_one_or_none()
            if tenant is None:
                raise LookupError(f"Tenant {tenant_id} nicht gefunden.")

            if tenant.plan_tier == "free" and not tenant.is_system_admin:
                self._db.rollback()
                raise PlanFeatureForbiddenError(
                    "Das Freischalten von Shops erfordert mindestens den Pro-Plan."
                )

            shop = self._db.get(GlobalShop, shop_id)
            if shop is None:
                self._db.rollback()
                raise LookupError(f"GlobalShop {shop_id} nicht gefunden.")

            profile = self._db.execute(
                select(TenantShopProfile)
                .where(
                    TenantShopProfile.tenant_id == tenant_id,
                    TenantShopProfile.shop_id == shop_id,
                )
                .with_for_update()
            ).scalar_one_or_none()

            # 2. Idempotenz: Bereits freigeschalteter Shop kostet dauerhaft 0 Credits
            if profile is not None and profile.is_unlocked:
                remaining = tenant.credit_balance
                prof_id = profile.id
                self._db.commit()
                return UnlockShopResult(
                    tenant_id=tenant_id,
                    shop_id=shop_id,
                    profile_id=prof_id,
                    already_unlocked=True,
                    credits_charged=0,
                    remaining_credits=remaining,
                    traffic_enrichment_triggered=False,
                )

            if profile is not None and profile.is_blacklisted:
                self._db.rollback()
                raise ShopUnlockBlockedError(
                    "Dieser Shop steht auf Ihrer Blacklist und wurde nicht abgebucht."
                )

            # 3. DSGVO-Fairness: Kein Credit-Abzug, falls vorhandene Kontakte vollständig widersprochen haben
            total_contacts = int(
                self._db.execute(
                    select(func.count(GlobalContact.id)).where(
                        GlobalContact.shop_id == shop_id
                    )
                ).scalar_one()
            )
            active_contacts = list(
                self._db.execute(
                    select(GlobalContact).where(
                        GlobalContact.shop_id == shop_id,
                        GlobalContact.is_opted_out.is_(False),
                    )
                )
                .scalars()
                .all()
            )
            if total_contacts > 0 and len(active_contacts) == 0:
                self._db.rollback()
                raise ShopUnlockBlockedError(
                    "Für diesen Shop liegt ein DSGVO-Widerspruch aller Kontakte vor; es wurden keine Credits abgezogen."
                )

            # 4. Guthabenprüfung unter aktivem Tenant-Lock (System-Admin hat kostenfreien Vollzugriff)
            effective_cost = 0 if tenant.is_system_admin else credit_cost
            if effective_cost > 0 and tenant.credit_balance < effective_cost:
                available = tenant.credit_balance
                self._db.rollback()
                raise InsufficientCreditsError(
                    available=available,
                    required=effective_cost,
                )

            # 5. Profil anlegen/aktualisieren (inkl. initialem Mandanten-ICP-Score falls noch leer)
            if profile is None:
                score_res, breakdown = evaluate_shop_and_breakdown_for_tenant(
                    shop=shop,
                    active_contacts=active_contacts,
                    icp_weights=tenant.icp_weights,
                    is_blacklisted=False,
                )
                profile = TenantShopProfile(
                    tenant_id=tenant_id,
                    shop_id=shop_id,
                    icp_score=score_res.total_score,
                    icp_breakdown=breakdown,
                    is_unlocked=True,
                    unlocked_at=now,
                    is_blacklisted=False,
                    created_at=now,
                    updated_at=now,
                )
                self._db.add(profile)
                self._db.flush()
            else:
                if profile.icp_score is None:
                    score_res, breakdown = evaluate_shop_and_breakdown_for_tenant(
                        shop=shop,
                        active_contacts=active_contacts,
                        icp_weights=tenant.icp_weights,
                        is_blacklisted=False,
                    )
                    profile.icp_score = score_res.total_score
                    profile.icp_breakdown = breakdown
                profile.is_unlocked = True
                profile.unlocked_at = now
                profile.updated_at = now

            # 6. Unveränderlicher Ledger-Eintrag (DB-Trigger zieht credit_balance atomar ab)
            if effective_cost > 0:
                self._db.add(
                    CreditLedgerEntry(
                        tenant_id=tenant_id,
                        amount=-effective_cost,
                        reason="unlock_shop",
                        reference_shop_id=shop_id,
                        created_by_user_id=user_id,
                        created_at=now,
                    )
                )

            needs_traffic = trigger_traffic_enrichment and (
                shop.traffic_estimate is None
                or not is_timestamp_fresh(
                    shop.traffic_fetched_at,
                    now=now,
                    ttl_days=self._traffic_ttl_days,
                )
            )
            self._db.commit()
            self._db.refresh(tenant)
            remaining = tenant.credit_balance
            prof_id = profile.id
        finally:
            clear_session_rls_context(self._db)

        # 7. Gezieltes DataForSEO Labs Bulk Traffic Enrichment erst NACH erfolgreichem Unlock
        traffic_triggered = False
        if needs_traffic:
            if self._queue is not None:
                await self._queue.enqueue(
                    "saas.enrich_shop_traffic",
                    {"shop_ids": [str(shop_id)]},
                    idempotency_key=f"saas_traffic:{shop_id}",
                    max_attempts=settings.worker_max_job_attempts,
                )
                traffic_triggered = True
            elif self._traffic_provider is not None:
                updated = await self.enrich_shops_traffic([shop_id])
                traffic_triggered = updated > 0

        return UnlockShopResult(
            tenant_id=tenant_id,
            shop_id=shop_id,
            profile_id=prof_id,
            already_unlocked=False,
            credits_charged=effective_cost,
            remaining_credits=remaining,
            traffic_enrichment_triggered=traffic_triggered,
        )

    async def enrich_shops_traffic(
        self,
        shop_ids: list[uuid.UUID],
        *,
        force: bool = False,
    ) -> int:
        """
        Führt für 1..1.000 Shops gebündelt DataForSEO Labs Bulk Traffic Estimation aus
        und speichert traffic_estimate + traffic_fetched_at in global_shops.
        """
        if not shop_ids:
            return 0

        now = datetime.now(timezone.utc)
        shops = list(
            self._db.execute(
                select(GlobalShop).where(GlobalShop.id.in_(shop_ids))
            )
            .scalars()
            .all()
        )
        targets = [
            s
            for s in shops
            if force
            or s.traffic_estimate is None
            or not is_timestamp_fresh(
                s.traffic_fetched_at,
                now=now,
                ttl_days=self._traffic_ttl_days,
            )
        ]
        if not targets:
            return 0

        provider = self._traffic_provider or build_platform_traffic_provider()
        if provider.provider_code == "noop":
            return 0

        domains = [s.domain.lower() for s in targets]
        resp = await provider.estimate_bulk_traffic(domains, country_code="DE")

        updated_count = 0
        for shop in targets:
            est = resp.estimates_by_domain.get(shop.domain.lower())
            if est is not None:
                total_etv = (est.monthly_organic_etv or 0) + (est.monthly_paid_etv or 0)
                shop.traffic_estimate = (
                    total_etv
                    if (est.monthly_organic_etv is not None or est.monthly_paid_etv is not None)
                    else None
                )
                existing_payload = dict(shop.raw_dataforseo_payload or {})
                existing_payload["traffic_labs"] = est.raw_metrics
                shop.raw_dataforseo_payload = existing_payload
                shop.traffic_fetched_at = est.fetched_at
                shop.updated_at = est.fetched_at
                updated_count += 1
            else:
                # Auch Null-Treffer mit Zeitstempel markieren, um Re-Fetch-Schleifen innerhalb der 30 Tage zu verhindern
                shop.traffic_fetched_at = now
                shop.updated_at = now

        self._db.commit()
        return updated_count
