from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import uuid

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.security import mask_secret
from app.core.config import settings
from app.crm.base import CrmConfigurationError, CrmLeadPayload, CrmSyncError
from app.crm.hubspot import HubSpotCrmAdapter
from app.db.models.saas_models import (
    GlobalContact,
    GlobalShop,
    Tenant,
    TenantShopProfile,
)
from app.db.rls import bind_session_rls_context, clear_session_rls_context
from app.saas.credit_service import ShopUnlockBlockedError
from app.saas.crypto import SecretVaultService
from app.saas.scoring_service import (
    PlanFeatureForbiddenError,
    evaluate_shop_and_breakdown_for_tenant,
)


@dataclass(frozen=True)
class HubSpotIntegrationStatus:
    is_connected: bool
    masked_token: str | None


@dataclass(frozen=True)
class HubSpotShopSyncResult:
    shop_id: uuid.UUID
    domain: str
    hubspot_company_id: str | None
    sync_status: str
    action: str
    error: str | None = None


class TenantHubSpotService:
    """
    Mandantenisolierter HubSpot-CRM-Sync für den Agency-Plan:
    - Speichert den Private-App-Token verschlüsselt in tenants.hubspot_token_encrypted.
    - Synchronisiert ausschließlich freigeschaltete (is_unlocked = true), nicht-geblacklistete Shops.
    - Überträgt niemals Kontakte mit DSGVO-Widerspruch (is_opted_out = true).
    """

    def __init__(
        self,
        db: Session,
        *,
        vault: SecretVaultService | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._db = db
        self._vault = vault or SecretVaultService()
        self._transport = transport

    @staticmethod
    def _ensure_agency_plan(tenant: Tenant) -> None:
        if tenant.plan_tier != "agency" and not tenant.is_system_admin:
            raise PlanFeatureForbiddenError(
                "Direkter HubSpot-CRM-Sync ist exklusiv im Agency-Plan verfügbar."
            )

    @staticmethod
    def _ensure_owner_role(user_role: str) -> None:
        if user_role != "owner":
            raise PermissionError(
                "Nur Mandanten-Owner dürfen CRM-Integrationen verbinden oder trennen."
            )

    def get_status(self, tenant_id: uuid.UUID) -> HubSpotIntegrationStatus:
        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            tenant = self._db.get(Tenant, tenant_id)
            if tenant is None:
                raise LookupError(f"Tenant {tenant_id} nicht gefunden.")
            if not tenant.hubspot_token_encrypted:
                if tenant.is_system_admin and settings.hubspot_access_token:
                    return HubSpotIntegrationStatus(
                        is_connected=True,
                        masked_token=mask_secret(settings.hubspot_access_token),
                    )
                return HubSpotIntegrationStatus(is_connected=False, masked_token=None)
            decrypted = self._vault.decrypt_secret(tenant.hubspot_token_encrypted)
            return HubSpotIntegrationStatus(
                is_connected=True,
                masked_token=mask_secret(decrypted),
            )
        finally:
            clear_session_rls_context(self._db)

    def connect_token(
        self,
        *,
        tenant_id: uuid.UUID,
        user_role: str,
        access_token: str,
    ) -> HubSpotIntegrationStatus:
        self._ensure_owner_role(user_role)
        clean_token = access_token.strip()
        if len(clean_token) < 8:
            raise ValueError("Bitte einen gültigen HubSpot Private App Token angeben.")

        encrypted = self._vault.encrypt_secret(clean_token)
        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            tenant = self._db.execute(
                select(Tenant).where(Tenant.id == tenant_id).with_for_update()
            ).scalar_one_or_none()
            if tenant is None:
                raise LookupError(f"Tenant {tenant_id} nicht gefunden.")
            self._ensure_agency_plan(tenant)

            tenant.hubspot_token_encrypted = encrypted
            tenant.updated_at = datetime.now(timezone.utc)
            self._db.commit()
            return HubSpotIntegrationStatus(
                is_connected=True,
                masked_token=mask_secret(clean_token),
            )
        finally:
            clear_session_rls_context(self._db)

    def disconnect_token(
        self,
        *,
        tenant_id: uuid.UUID,
        user_role: str,
    ) -> None:
        self._ensure_owner_role(user_role)
        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            tenant = self._db.execute(
                select(Tenant).where(Tenant.id == tenant_id).with_for_update()
            ).scalar_one_or_none()
            if tenant is None:
                raise LookupError(f"Tenant {tenant_id} nicht gefunden.")
            tenant.hubspot_token_encrypted = None
            tenant.updated_at = datetime.now(timezone.utc)
            self._db.commit()
        finally:
            clear_session_rls_context(self._db)

    @staticmethod
    def _build_crm_payload(
        shop: GlobalShop,
        profile: TenantShopProfile,
        active_contacts: list[GlobalContact],
    ) -> CrmLeadPayload:
        primary = active_contacts[0] if active_contacts else None
        breakdown = profile.icp_breakdown or {}
        fs = shop.fulfillment_signals or {}
        tech = shop.tech_stack or {}

        raw_reasons = breakdown.get("reasons") or []
        top_reasons = [
            str(r.get("reason")).strip()
            for r in raw_reasons[:3]
            if isinstance(r, dict) and r.get("reason")
        ]

        return CrmLeadPayload(
            registrable_domain=shop.domain,
            canonical_url=shop.canonical_url or f"https://{shop.domain}/",
            tier=str(breakdown.get("tier") or "B"),
            total_score=profile.icp_score if profile.icp_score is not None else Decimal("0.00"),
            legal_name=shop.company_name,
            legal_form=shop.legal_form,
            detected_platform=shop.shop_system,
            postal_code=shop.postal_code,
            city=shop.city,
            country_code=shop.country_code,
            contact_email=primary.email if primary else None,
            contact_phone=primary.phone if primary else None,
            decision_maker_name=primary.full_name if primary else None,
            decision_maker_role=primary.role if primary else None,
            shipping_carriers=list(
                fs.get("shipping_carriers") or tech.get("shipping_carriers") or []
            ),
            self_fulfillment_hint=bool(
                (fs.get("signals") or {}).get("self_fulfillment_hint")
            ),
            fulfillment_status=str(fs.get("fulfillment_status") or "unknown"),
            lead_type=str(breakdown.get("lead_type") or "unknown"),
            fit_score=Decimal(str(breakdown["fit_score"]))
            if "fit_score" in breakdown
            else None,
            intent_score=Decimal(str(breakdown["intent_score"]))
            if "intent_score" in breakdown
            else None,
            confidence_score=Decimal(str(breakdown["confidence_score"]))
            if "confidence_score" in breakdown
            else None,
            estimated_monthly_orders=fs.get("estimated_monthly_orders"),
            monthly_order_range=str(fs.get("monthly_order_range") or "unknown"),
            estimated_sku_count=fs.get("estimated_sku_count"),
            vat_id=shop.vat_id,
            top_reasons=top_reasons,
        )

    async def sync_unlocked_shop(
        self,
        *,
        tenant_id: uuid.UUID,
        shop_id: uuid.UUID,
    ) -> HubSpotShopSyncResult:
        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            tenant = self._db.get(Tenant, tenant_id)
            if tenant is None:
                raise LookupError(f"Tenant {tenant_id} nicht gefunden.")
            self._ensure_agency_plan(tenant)

            if tenant.hubspot_token_encrypted:
                raw_token = self._vault.decrypt_secret(tenant.hubspot_token_encrypted)
            elif tenant.is_system_admin and settings.hubspot_access_token:
                raw_token = settings.hubspot_access_token
            else:
                raise CrmConfigurationError(
                    "Kein HubSpot Access Token für diesen Mandanten hinterlegt."
                )

            shop = self._db.get(GlobalShop, shop_id)
            if shop is None:
                raise LookupError(f"Shop {shop_id} nicht gefunden.")

            active_contacts = list(
                self._db.execute(
                    select(GlobalContact)
                    .where(
                        GlobalContact.shop_id == shop_id,
                        GlobalContact.is_opted_out.is_(False),
                    )
                    .order_by(GlobalContact.created_at.asc())
                )
                .scalars()
                .all()
            )

            profile = self._db.execute(
                select(TenantShopProfile).where(
                    TenantShopProfile.tenant_id == tenant_id,
                    TenantShopProfile.shop_id == shop_id,
                )
            ).scalar_one_or_none()

            if profile is not None and profile.is_blacklisted:
                raise ShopUnlockBlockedError(
                    "Geblacklistete Shops werden nicht zu HubSpot synchronisiert."
                )

            if (profile is None or not profile.is_unlocked) and not tenant.is_system_admin:
                raise ShopUnlockBlockedError(
                    "Nur bereits freigeschaltete Shops können zu HubSpot synchronisiert werden."
                )

            now_init = datetime.now(timezone.utc)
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
                    unlocked_at=now_init,
                    is_blacklisted=False,
                    created_at=now_init,
                    updated_at=now_init,
                )
                self._db.add(profile)
                self._db.commit()
                self._db.refresh(profile)
            elif profile.icp_score is None:
                score_res, breakdown = evaluate_shop_and_breakdown_for_tenant(
                    shop=shop,
                    active_contacts=active_contacts,
                    icp_weights=tenant.icp_weights,
                    is_blacklisted=profile.is_blacklisted,
                )
                profile.icp_score = score_res.total_score
                profile.icp_breakdown = breakdown
                profile.updated_at = now_init
                self._db.commit()
                self._db.refresh(profile)

            payload = self._build_crm_payload(shop, profile, active_contacts)
            domain_str = shop.domain
        finally:
            clear_session_rls_context(self._db)

        adapter = HubSpotCrmAdapter(
            access_token=raw_token,
            base_url=settings.hubspot_base_url,
            timeout_seconds=settings.hubspot_timeout_seconds,
            transport=self._transport,
        )

        now = datetime.now(timezone.utc)
        try:
            upsert_res = await adapter.upsert_lead(payload)
            sync_status = "synced"
            action = upsert_res.action
            company_id: str | None = upsert_res.external_object_id
            err_msg: str | None = None
        except CrmSyncError as exc:
            sync_status = "failed"
            action = "failed"
            company_id = None
            err_msg = str(exc)[:500]

        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            prof_upd = self._db.execute(
                select(TenantShopProfile).where(
                    TenantShopProfile.tenant_id == tenant_id,
                    TenantShopProfile.shop_id == shop_id,
                )
            ).scalar_one()
            if company_id is not None:
                prof_upd.hubspot_company_id = company_id
            prof_upd.hubspot_sync_status = sync_status
            prof_upd.hubspot_synced_at = now
            prof_upd.updated_at = now
            self._db.commit()
            final_company_id = prof_upd.hubspot_company_id
        finally:
            clear_session_rls_context(self._db)

        return HubSpotShopSyncResult(
            shop_id=shop_id,
            domain=domain_str,
            hubspot_company_id=final_company_id,
            sync_status=sync_status,
            action=action,
            error=err_msg,
        )

    async def sync_batch(
        self,
        *,
        tenant_id: uuid.UUID,
        shop_ids: list[uuid.UUID] | None = None,
        limit: int = 50,
        qualified_only: bool = True,
    ) -> dict[str, int]:
        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            tenant = self._db.get(Tenant, tenant_id)
            if tenant is None:
                raise LookupError(f"Tenant {tenant_id} nicht gefunden.")
            self._ensure_agency_plan(tenant)

            if shop_ids:
                target_ids = list(dict.fromkeys(shop_ids))[:limit]
            elif tenant.is_system_admin:
                rows = (
                    self._db.execute(
                        select(GlobalShop.id, TenantShopProfile)
                        .outerjoin(
                            TenantShopProfile,
                            (TenantShopProfile.shop_id == GlobalShop.id)
                            & (TenantShopProfile.tenant_id == tenant_id),
                        )
                        .order_by(
                            TenantShopProfile.icp_score.desc().nullslast(),
                            GlobalShop.updated_at.desc(),
                        )
                        .limit(limit * 2)
                    )
                    .all()
                )
                target_ids = []
                for sid, prof in rows:
                    if prof is not None and prof.is_blacklisted:
                        continue
                    if qualified_only and prof is not None and prof.icp_breakdown:
                        if not prof.icp_breakdown.get("is_qualified_lead"):
                            continue
                    target_ids.append(sid)
                    if len(target_ids) >= limit:
                        break
            else:
                profs = (
                    self._db.execute(
                        select(TenantShopProfile)
                        .where(
                            TenantShopProfile.tenant_id == tenant_id,
                            TenantShopProfile.is_unlocked.is_(True),
                            TenantShopProfile.is_blacklisted.is_(False),
                        )
                        .order_by(TenantShopProfile.icp_score.desc().nullslast())
                        .limit(limit * 2)
                    )
                    .scalars()
                    .all()
                )
                target_ids = []
                for prof in profs:
                    if qualified_only and prof.icp_breakdown:
                        if not prof.icp_breakdown.get("is_qualified_lead"):
                            continue
                    target_ids.append(prof.shop_id)
                    if len(target_ids) >= limit:
                        break
        finally:
            clear_session_rls_context(self._db)

        created = 0
        updated = 0
        failed = 0
        skipped = 0

        for sid in target_ids:
            try:
                res = await self.sync_unlocked_shop(tenant_id=tenant_id, shop_id=sid)
                if res.sync_status == "synced":
                    if res.action == "created":
                        created += 1
                    else:
                        updated += 1
                else:
                    failed += 1
            except ShopUnlockBlockedError:
                skipped += 1

        return {
            "created": created,
            "updated": updated,
            "failed": failed,
            "skipped": skipped,
        }
