from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
import time
from typing import Any, Literal
import uuid

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.models.saas_models import (
    FREE_PLAN_DAILY_LIVE_SEARCH_LIMIT,
    PlanTierLiteral,
    Tenant,
)
from app.db.rls import (
    bind_session_rls_context,
    clear_session_rls_context,
    resolve_tenant_id_by_stripe_customer,
)
from app.saas.credit_service import CreditLedgerService
from app.scripts.seed_saas_from_legacy import PLAN_DEFAULT_DAILY_LIVE_SEARCH_LIMITS


class StripeConfigurationError(ValueError):
    pass


class StripeSignatureError(PermissionError):
    pass


class StripeUpstreamError(RuntimeError):
    pass


@dataclass(frozen=True)
class StripeCheckoutResult:
    session_id: str
    checkout_url: str


@dataclass(frozen=True)
class StripePortalResult:
    portal_url: str


@dataclass(frozen=True)
class StripeWebhookProcessResult:
    event_id: str
    event_type: str
    handled: bool
    tenant_id: uuid.UUID | None = None
    credits_granted: int = 0
    updated_plan_tier: str | None = None


def verify_stripe_webhook_signature(
    *,
    raw_body: bytes,
    signature_header: str | None,
    webhook_secret: str | None,
    tolerance_seconds: int = 300,
    now_epoch: int | None = None,
) -> None:
    secret = (webhook_secret or "").strip()
    if not secret:
        raise StripeConfigurationError("STRIPE_WEBHOOK_SECRET ist nicht konfiguriert.")
    if not signature_header or not signature_header.strip():
        raise StripeSignatureError("Stripe-Signature Header fehlt.")

    timestamp_str: str | None = None
    v1_signatures: list[str] = []
    for part in signature_header.split(","):
        k, _, v = part.strip().partition("=")
        if k == "t" and v:
            timestamp_str = v
        elif k == "v1" and v:
            v1_signatures.append(v)

    if not timestamp_str or not v1_signatures:
        raise StripeSignatureError("Ungültiges Stripe-Signature Format.")

    try:
        ts_val = int(timestamp_str)
    except ValueError as exc:
        raise StripeSignatureError("Ungültiger Stripe-Signature Zeitstempel.") from exc

    ref_now = now_epoch if now_epoch is not None else int(time.time())
    if abs(ref_now - ts_val) > tolerance_seconds:
        raise StripeSignatureError(
            "Stripe-Webhook Zeitstempel liegt außerhalb des Replay-Toleranzfensters."
        )

    signed_payload = timestamp_str.encode("ascii") + b"." + raw_body
    expected_hex = hmac.new(
        secret.encode("utf-8"),
        signed_payload,
        hashlib.sha256,
    ).hexdigest()

    if not any(hmac.compare_digest(expected_hex, sig) for sig in v1_signatures):
        raise StripeSignatureError("Stripe-Webhook HMAC-Signaturprüfung fehlgeschlagen.")


class StripeBillingService:
    """
    Stripe Billing-Integration (Checkout, Customer Portal & signierte Webhooks):
    - Subscriptions für 'pro' und 'agency' inkl. monatlicher Credit-Allowance.
    - Einmalige Credit-Top-up-Pakete ('stripe_topup').
    - Vollständig idempotent über credit_ledger.external_payment_id.
    """

    def __init__(
        self,
        db: Session,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._db = db
        self._transport = transport
        self._credits = CreditLedgerService(db)

    def _ensure_secret_key(self) -> str:
        key = (settings.stripe_secret_key or "").strip()
        if not key:
            raise StripeConfigurationError("STRIPE_SECRET_KEY ist nicht konfiguriert.")
        return key

    def _resolve_price_for_checkout(
        self,
        *,
        checkout_kind: Literal["subscription", "topup"],
        target_plan: Literal["pro", "agency"] | None,
        credits_amount: int | None,
    ) -> tuple[str, dict[str, str]]:
        if checkout_kind == "subscription":
            if target_plan == "pro":
                price_id = (settings.stripe_price_pro_monthly or "").strip()
                if not price_id:
                    raise StripeConfigurationError(
                        "STRIPE_PRICE_PRO_MONTHLY ist nicht konfiguriert."
                    )
                return price_id, {
                    "checkout_kind": "subscription",
                    "target_plan": "pro",
                }
            if target_plan == "agency":
                price_id = (settings.stripe_price_agency_monthly or "").strip()
                if not price_id:
                    raise StripeConfigurationError(
                        "STRIPE_PRICE_AGENCY_MONTHLY ist nicht konfiguriert."
                    )
                return price_id, {
                    "checkout_kind": "subscription",
                    "target_plan": "agency",
                }
            raise ValueError("Für Subscription-Checkout muss target_plan 'pro' oder 'agency' sein.")

        price_id = (settings.stripe_price_credits_100 or "").strip()
        if not price_id:
            raise StripeConfigurationError(
                "STRIPE_PRICE_CREDITS_100 ist nicht konfiguriert."
            )
        pack_credits = credits_amount if (credits_amount and credits_amount > 0) else 100
        return price_id, {
            "checkout_kind": "topup",
            "credits_amount": str(pack_credits),
        }

    async def create_checkout_session(
        self,
        *,
        tenant_id: uuid.UUID,
        user_role: str,
        user_email: str,
        checkout_kind: Literal["subscription", "topup"],
        target_plan: Literal["pro", "agency"] | None = None,
        credits_amount: int | None = None,
        success_url: str,
        cancel_url: str,
    ) -> StripeCheckoutResult:
        if user_role != "owner":
            raise PermissionError("Nur Mandanten-Owner dürfen Abos oder Credits buchen.")

        secret_key = self._ensure_secret_key()
        price_id, meta = self._resolve_price_for_checkout(
            checkout_kind=checkout_kind,
            target_plan=target_plan,
            credits_amount=credits_amount,
        )

        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            tenant = self._db.get(Tenant, tenant_id)
            if tenant is None:
                raise LookupError(f"Tenant {tenant_id} nicht gefunden.")
            existing_customer_id = tenant.stripe_customer_id
        finally:
            clear_session_rls_context(self._db)

        mode = "subscription" if checkout_kind == "subscription" else "payment"
        form_data: dict[str, str] = {
            "mode": mode,
            "client_reference_id": str(tenant_id),
            "success_url": success_url,
            "cancel_url": cancel_url,
            "line_items[0][price]": price_id,
            "line_items[0][quantity]": "1",
            "metadata[tenant_id]": str(tenant_id),
        }
        for mk, mv in meta.items():
            form_data[f"metadata[{mk}]"] = mv
            if mode == "subscription":
                form_data[f"subscription_data[metadata][{mk}]"] = mv
        if mode == "subscription":
            form_data["subscription_data[metadata][tenant_id]"] = str(tenant_id)

        if existing_customer_id:
            form_data["customer"] = existing_customer_id
        else:
            form_data["customer_email"] = user_email

        async with httpx.AsyncClient(
            base_url=settings.stripe_api_base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {secret_key}"},
            timeout=15.0,
            transport=self._transport,
        ) as client:
            resp = await client.post("/v1/checkout/sessions", data=form_data)
            if resp.status_code >= 400:
                raise StripeUpstreamError(
                    f"Stripe Checkout fehlgeschlagen (HTTP {resp.status_code})."
                )
            body = resp.json()
            return StripeCheckoutResult(
                session_id=str(body["id"]),
                checkout_url=str(body["url"]),
            )

    async def create_billing_portal_session(
        self,
        *,
        tenant_id: uuid.UUID,
        user_role: str,
        return_url: str,
    ) -> StripePortalResult:
        if user_role != "owner":
            raise PermissionError("Nur Mandanten-Owner dürfen das Billing-Portal öffnen.")
        secret_key = self._ensure_secret_key()

        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            tenant = self._db.get(Tenant, tenant_id)
            if tenant is None:
                raise LookupError(f"Tenant {tenant_id} nicht gefunden.")
            if not tenant.stripe_customer_id:
                raise ValueError(
                    "Für diesen Mandanten existiert noch kein verknüpftes Stripe-Kundenkonto."
                )
            customer_id = tenant.stripe_customer_id
        finally:
            clear_session_rls_context(self._db)

        async with httpx.AsyncClient(
            base_url=settings.stripe_api_base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {secret_key}"},
            timeout=15.0,
            transport=self._transport,
        ) as client:
            resp = await client.post(
                "/v1/billing_portal/sessions",
                data={"customer": customer_id, "return_url": return_url},
            )
            if resp.status_code >= 400:
                raise StripeUpstreamError(
                    f"Stripe Billing Portal fehlgeschlagen (HTTP {resp.status_code})."
                )
            return StripePortalResult(portal_url=str(resp.json()["url"]))

    def _resolve_webhook_tenant_id(self, obj: dict[str, Any]) -> uuid.UUID | None:
        meta = obj.get("metadata") if isinstance(obj.get("metadata"), dict) else {}
        sub_details = (
            obj.get("subscription_details")
            if isinstance(obj.get("subscription_details"), dict)
            else {}
        )
        sub_meta = (
            sub_details.get("metadata")
            if isinstance(sub_details.get("metadata"), dict)
            else {}
        )
        candidates = [
            meta.get("tenant_id"),
            obj.get("client_reference_id"),
            sub_meta.get("tenant_id"),
        ]
        for raw_tid in candidates:
            if raw_tid:
                try:
                    return uuid.UUID(str(raw_tid))
                except ValueError:
                    continue

        cust_id = obj.get("customer")
        if isinstance(cust_id, str) and cust_id.strip():
            bind_session_rls_context(self._db, None, enforce_role=True)
            try:
                return resolve_tenant_id_by_stripe_customer(self._db, cust_id)
            finally:
                clear_session_rls_context(self._db)
        return None

    def _infer_plan_from_object(self, obj: dict[str, Any]) -> PlanTierLiteral | None:
        meta = obj.get("metadata") if isinstance(obj.get("metadata"), dict) else {}
        sub_details = (
            obj.get("subscription_details")
            if isinstance(obj.get("subscription_details"), dict)
            else {}
        )
        sub_meta = (
            sub_details.get("metadata")
            if isinstance(sub_details.get("metadata"), dict)
            else {}
        )
        for raw_plan in (meta.get("target_plan"), sub_meta.get("target_plan")):
            if raw_plan in ("pro", "agency", "free"):
                return raw_plan  # type: ignore[return-value]

        # Fallback: Price-ID aus Subscription-Items oder Invoice-Lines auswerten
        for container_key in ("items", "lines"):
            block = obj.get(container_key)
            data_rows = block.get("data") if isinstance(block, dict) else None
            if not isinstance(data_rows, list):
                continue
            for line in data_rows:
                if not isinstance(line, dict):
                    continue
                price_obj = line.get("price") if isinstance(line.get("price"), dict) else {}
                pid = str(price_obj.get("id") or "")
                if pid and pid == settings.stripe_price_agency_monthly:
                    return "agency"
                if pid and pid == settings.stripe_price_pro_monthly:
                    return "pro"
        return None

    def _update_tenant_stripe_and_plan(
        self,
        *,
        tenant_id: uuid.UUID,
        stripe_customer_id: str | None = None,
        stripe_subscription_id: str | None = None,
        clear_subscription: bool = False,
        plan_tier: PlanTierLiteral | None = None,
    ) -> str:
        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            tenant = self._db.execute(
                select(Tenant).where(Tenant.id == tenant_id).with_for_update()
            ).scalar_one_or_none()
            if tenant is None:
                raise LookupError(f"Tenant {tenant_id} nicht gefunden.")

            if stripe_customer_id:
                tenant.stripe_customer_id = stripe_customer_id
            if clear_subscription:
                tenant.stripe_subscription_id = None
            elif stripe_subscription_id:
                tenant.stripe_subscription_id = stripe_subscription_id

            if plan_tier is not None:
                tenant.plan_tier = plan_tier
                tenant.daily_live_search_limit = (
                    FREE_PLAN_DAILY_LIVE_SEARCH_LIMIT
                    if plan_tier == "free"
                    else PLAN_DEFAULT_DAILY_LIVE_SEARCH_LIMITS[plan_tier]
                )

            tenant.updated_at = datetime.now(timezone.utc)
            self._db.commit()
            return tenant.plan_tier
        finally:
            clear_session_rls_context(self._db)

    def process_webhook(
        self,
        *,
        raw_body: bytes,
        signature_header: str | None,
    ) -> StripeWebhookProcessResult:
        verify_stripe_webhook_signature(
            raw_body=raw_body,
            signature_header=signature_header,
            webhook_secret=settings.stripe_webhook_secret,
        )
        try:
            event = json.loads(raw_body.decode("utf-8"))
        except ValueError as exc:
            raise ValueError("Ungültiges Stripe-Event JSON.") from exc

        event_id = str(event.get("id") or "")
        event_type = str(event.get("type") or "")
        data_block = event.get("data") if isinstance(event.get("data"), dict) else {}
        obj = data_block.get("object") if isinstance(data_block.get("object"), dict) else {}

        tenant_id = self._resolve_webhook_tenant_id(obj)
        if tenant_id is None:
            return StripeWebhookProcessResult(
                event_id=event_id,
                event_type=event_type,
                handled=False,
            )

        cust_id = str(obj["customer"]) if obj.get("customer") else None

        if event_type == "checkout.session.completed":
            session_id = str(obj.get("id") or event_id)
            mode = str(obj.get("mode") or "")
            meta = obj.get("metadata") if isinstance(obj.get("metadata"), dict) else {}
            sub_id = str(obj["subscription"]) if obj.get("subscription") else None

            if mode == "payment" or meta.get("checkout_kind") == "topup":
                self._update_tenant_stripe_and_plan(
                    tenant_id=tenant_id,
                    stripe_customer_id=cust_id,
                )
                credits_val = max(1, int(meta.get("credits_amount") or 100))
                grant = self._credits.grant_credits(
                    tenant_id=tenant_id,
                    amount=credits_val,
                    reason="stripe_topup",
                    external_payment_id=f"stripe_cs:{session_id}",
                    note=f"Stripe Credit Top-up ({credits_val} Credits)",
                )
                return StripeWebhookProcessResult(
                    event_id=event_id,
                    event_type=event_type,
                    handled=True,
                    tenant_id=tenant_id,
                    credits_granted=0 if grant.already_processed else grant.amount,
                )

            target_plan = self._infer_plan_from_object(obj) or "pro"
            updated_plan = self._update_tenant_stripe_and_plan(
                tenant_id=tenant_id,
                stripe_customer_id=cust_id,
                stripe_subscription_id=sub_id,
                plan_tier=target_plan,
            )
            return StripeWebhookProcessResult(
                event_id=event_id,
                event_type=event_type,
                handled=True,
                tenant_id=tenant_id,
                updated_plan_tier=updated_plan,
            )

        if event_type == "invoice.paid":
            invoice_id = str(obj.get("id") or event_id)
            sub_id = str(obj["subscription"]) if obj.get("subscription") else None
            inferred_plan = self._infer_plan_from_object(obj)
            effective_plan = self._update_tenant_stripe_and_plan(
                tenant_id=tenant_id,
                stripe_customer_id=cust_id,
                stripe_subscription_id=sub_id,
                plan_tier=inferred_plan,
            )
            allowance = (
                settings.stripe_agency_monthly_credits
                if effective_plan == "agency"
                else (
                    settings.stripe_pro_monthly_credits
                    if effective_plan == "pro"
                    else 0
                )
            )
            granted_now = 0
            if allowance > 0:
                grant = self._credits.grant_credits(
                    tenant_id=tenant_id,
                    amount=allowance,
                    reason="monthly_allowance",
                    external_payment_id=f"stripe_in:{invoice_id}",
                    note=f"Monatliches {effective_plan.upper()}-Kontingent",
                )
                granted_now = 0 if grant.already_processed else grant.amount

            return StripeWebhookProcessResult(
                event_id=event_id,
                event_type=event_type,
                handled=True,
                tenant_id=tenant_id,
                credits_granted=granted_now,
                updated_plan_tier=effective_plan,
            )

        if event_type in ("customer.subscription.updated", "customer.subscription.deleted"):
            sub_status = str(obj.get("status") or "").lower()
            is_terminated = event_type == "customer.subscription.deleted" or sub_status in {
                "canceled",
                "unpaid",
                "incomplete_expired",
            }
            if is_terminated:
                new_plan = self._update_tenant_stripe_and_plan(
                    tenant_id=tenant_id,
                    stripe_customer_id=cust_id,
                    clear_subscription=True,
                    plan_tier="free",
                )
            else:
                target_plan = self._infer_plan_from_object(obj)
                new_plan = self._update_tenant_stripe_and_plan(
                    tenant_id=tenant_id,
                    stripe_customer_id=cust_id,
                    stripe_subscription_id=str(obj.get("id") or "") or None,
                    plan_tier=target_plan,
                )
            return StripeWebhookProcessResult(
                event_id=event_id,
                event_type=event_type,
                handled=True,
                tenant_id=tenant_id,
                updated_plan_tier=new_plan,
            )

        return StripeWebhookProcessResult(
            event_id=event_id,
            event_type=event_type,
            handled=False,
            tenant_id=tenant_id,
        )
