from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
import secrets
import time
from typing import Any
import uuid

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.auth_service import AuthConflictError, AuthError
from app.auth.security import (
    hash_password,
    hash_session_token,
    validate_password_strength,
)
from app.core.config import settings
from app.crawler.ssrf import (
    BlockedTargetError,
    DnsResolutionError,
    IpResolver,
    default_dns_resolver,
    validate_outbound_url,
)
from app.db.models.saas_models import (
    Tenant,
    TenantApiKey,
    TenantUser,
    TenantWebhookEndpoint,
)
from app.db.rls import (
    bind_session_rls_context,
    clear_session_rls_context,
    resolve_auth_target_by_email,
)
from app.saas.crypto import SecretVaultService
from app.saas.scoring_service import PlanFeatureForbiddenError
from app.workers.queue import RedisJobQueue

API_KEY_PREFIX = "fli_ak_"
SUPPORTED_WEBHOOK_EVENTS: frozenset[str] = frozenset(
    {"lead.unlocked", "lead.hubspot_synced"}
)


@dataclass(frozen=True)
class CreatedApiKeySecret:
    key_record: TenantApiKey
    plaintext_key: str


@dataclass(frozen=True)
class CreatedWebhookSecret:
    endpoint: TenantWebhookEndpoint
    plaintext_signing_secret: str


class AgencyManagementService:
    """
    Agency-Tier Funktionen unter PostgreSQL RLS:
    - Team-Seats (Owner lädt Member in denselben Mandanten ein / entfernt sie).
    - API-Keys (gehashte Bearer-Keys 'fli_ak_...' für Headless-/API-Zugriff).
    - Outbound-Webhooks (SSRF-validiert + HMAC-SHA256 signiert, verschlüsseltes Secret).
    """

    def __init__(
        self,
        db: Session,
        *,
        vault: SecretVaultService | None = None,
        ip_resolver: IpResolver = default_dns_resolver,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._db = db
        self._vault = vault or SecretVaultService()
        self._ip_resolver = ip_resolver
        self._transport = transport

    @staticmethod
    def _ensure_agency(tenant: Tenant) -> None:
        if tenant.plan_tier != "agency" and not tenant.is_system_admin:
            raise PlanFeatureForbiddenError(
                "Team-Seats, API-Keys und Webhooks sind exklusiv im Agency-Plan verfügbar."
            )

    @staticmethod
    def _ensure_owner(acting_role: str) -> None:
        if acting_role != "owner":
            raise PermissionError(
                "Diese Aktion erfordert Mandanten-Owner-Berechtigungen."
            )

    # --- 1. Team-Seats ---

    def list_team_members(self, *, tenant_id: uuid.UUID) -> list[TenantUser]:
        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            tenant = self._db.get(Tenant, tenant_id)
            if tenant is None:
                raise LookupError(f"Tenant {tenant_id} nicht gefunden.")
            self._ensure_agency(tenant)

            members = list(
                self._db.execute(
                    select(TenantUser)
                    .where(TenantUser.tenant_id == tenant_id)
                    .order_by(TenantUser.created_at.asc())
                )
                .scalars()
                .all()
            )
            for m in members:
                self._db.expunge(m)
            return members
        finally:
            clear_session_rls_context(self._db)

    def add_team_member(
        self,
        *,
        tenant_id: uuid.UUID,
        acting_role: str,
        email: str,
        full_name: str,
        password: str,
        role: str = "member",
    ) -> TenantUser:
        self._ensure_owner(acting_role)
        clean_email = email.strip().lower()
        if "@" not in clean_email or "." not in clean_email.split("@", 1)[-1]:
            raise AuthError("Bitte eine gültige E-Mail-Adresse eingeben.")
        if role not in ("owner", "member"):
            raise ValueError("Rolle muss 'owner' oder 'member' sein.")
        try:
            validate_password_strength(password, email=clean_email)
        except ValueError as exc:
            raise AuthError(str(exc)) from exc

        clean_name = full_name.strip()
        if len(clean_name) < 2:
            raise AuthError("Bitte einen gültigen Namen eingeben (mind. 2 Zeichen).")

        bind_session_rls_context(self._db, None, enforce_role=True)
        try:
            if resolve_auth_target_by_email(self._db, clean_email) is not None:
                raise AuthConflictError(
                    "Für diese E-Mail-Adresse existiert bereits ein Benutzerkonto."
                )

            bind_session_rls_context(self._db, tenant_id, enforce_role=True)
            tenant = self._db.execute(
                select(Tenant).where(Tenant.id == tenant_id).with_for_update()
            ).scalar_one_or_none()
            if tenant is None:
                raise LookupError(f"Tenant {tenant_id} nicht gefunden.")
            self._ensure_agency(tenant)

            seat_count = int(
                self._db.execute(
                    select(func.count(TenantUser.id)).where(
                        TenantUser.tenant_id == tenant_id
                    )
                ).scalar_one()
            )
            if seat_count >= settings.agency_max_team_seats:
                raise ValueError(
                    f"Maximale Anzahl an Team-Seats ({settings.agency_max_team_seats}) erreicht."
                )

            now = datetime.now(timezone.utc)
            member = TenantUser(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                email=clean_email,
                full_name=clean_name,
                password_hash=hash_password(password),
                role=role,
                is_active=True,
                failed_login_attempts=0,
                password_changed_at=now,
                created_at=now,
                updated_at=now,
            )
            self._db.add(member)
            self._db.commit()
            self._db.refresh(member)
            self._db.expunge(member)
            return member
        finally:
            clear_session_rls_context(self._db)

    def remove_team_member(
        self,
        *,
        tenant_id: uuid.UUID,
        acting_user_id: uuid.UUID,
        acting_role: str,
        target_user_id: uuid.UUID,
    ) -> None:
        self._ensure_owner(acting_role)
        if target_user_id == acting_user_id:
            raise ValueError("Der aktive Owner kann sich nicht selbst entfernen.")

        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            tenant = self._db.get(Tenant, tenant_id)
            if tenant is None:
                raise LookupError(f"Tenant {tenant_id} nicht gefunden.")
            self._ensure_agency(tenant)

            target = self._db.execute(
                select(TenantUser).where(
                    TenantUser.id == target_user_id,
                    TenantUser.tenant_id == tenant_id,
                )
            ).scalar_one_or_none()
            if target is None:
                raise LookupError(f"Team-Mitglied {target_user_id} nicht gefunden.")

            self._db.delete(target)
            self._db.commit()
        finally:
            clear_session_rls_context(self._db)

    # --- 2. Agency API-Keys ---

    def create_api_key(
        self,
        *,
        tenant_id: uuid.UUID,
        acting_user_id: uuid.UUID,
        acting_role: str,
        name: str,
    ) -> CreatedApiKeySecret:
        self._ensure_owner(acting_role)
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("API-Key-Name darf nicht leer sein.")

        raw_key = f"{API_KEY_PREFIX}{secrets.token_urlsafe(32)}"
        key_prefix = raw_key[:14]
        key_hash = hash_session_token(raw_key)
        now = datetime.now(timezone.utc)

        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            tenant = self._db.get(Tenant, tenant_id)
            if tenant is None:
                raise LookupError(f"Tenant {tenant_id} nicht gefunden.")
            self._ensure_agency(tenant)

            record = TenantApiKey(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                created_by_user_id=acting_user_id,
                name=clean_name,
                key_prefix=key_prefix,
                key_hash=key_hash,
                created_at=now,
            )
            self._db.add(record)
            self._db.commit()
            self._db.refresh(record)
            self._db.expunge(record)
            return CreatedApiKeySecret(key_record=record, plaintext_key=raw_key)
        finally:
            clear_session_rls_context(self._db)

    def list_api_keys(self, *, tenant_id: uuid.UUID) -> list[TenantApiKey]:
        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            tenant = self._db.get(Tenant, tenant_id)
            if tenant is None:
                raise LookupError(f"Tenant {tenant_id} nicht gefunden.")
            self._ensure_agency(tenant)

            rows = list(
                self._db.execute(
                    select(TenantApiKey)
                    .where(
                        TenantApiKey.tenant_id == tenant_id,
                        TenantApiKey.revoked_at.is_(None),
                    )
                    .order_by(TenantApiKey.created_at.desc())
                )
                .scalars()
                .all()
            )
            for r in rows:
                self._db.expunge(r)
            return rows
        finally:
            clear_session_rls_context(self._db)

    def revoke_api_key(
        self,
        *,
        tenant_id: uuid.UUID,
        acting_role: str,
        key_id: uuid.UUID,
    ) -> None:
        self._ensure_owner(acting_role)
        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            tenant = self._db.get(Tenant, tenant_id)
            if tenant is None:
                raise LookupError(f"Tenant {tenant_id} nicht gefunden.")
            self._ensure_agency(tenant)

            row = self._db.execute(
                select(TenantApiKey).where(
                    TenantApiKey.id == key_id,
                    TenantApiKey.tenant_id == tenant_id,
                )
            ).scalar_one_or_none()
            if row is None:
                raise LookupError(f"API-Key {key_id} nicht gefunden.")

            row.revoked_at = datetime.now(timezone.utc)
            self._db.commit()
        finally:
            clear_session_rls_context(self._db)

    # --- 3. Outbound-Webhooks (SSRF-geschützt + HMAC-SHA256 signiert) ---

    def _validate_webhook_url(self, target_url: str) -> str:
        cleaned = target_url.strip()
        try:
            validate_outbound_url(cleaned, ip_resolver=self._ip_resolver)
        except (BlockedTargetError, DnsResolutionError) as exc:
            raise ValueError(f"Unsichere oder nicht erreichbare Webhook-URL: {exc}") from exc
        return cleaned

    def create_webhook_endpoint(
        self,
        *,
        tenant_id: uuid.UUID,
        acting_role: str,
        target_url: str,
        events: list[str],
    ) -> CreatedWebhookSecret:
        self._ensure_owner(acting_role)
        clean_url = self._validate_webhook_url(target_url)
        clean_events = sorted({e.strip() for e in events if e and e.strip()})
        if not clean_events or not set(clean_events).issubset(SUPPORTED_WEBHOOK_EVENTS):
            allowed = ", ".join(sorted(SUPPORTED_WEBHOOK_EVENTS))
            raise ValueError(f"Ungültige Webhook-Events. Erlaubt: {allowed}")

        raw_secret = f"whsec_{secrets.token_urlsafe(24)}"
        encrypted_secret = self._vault.encrypt_secret(raw_secret)
        now = datetime.now(timezone.utc)

        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            tenant = self._db.get(Tenant, tenant_id)
            if tenant is None:
                raise LookupError(f"Tenant {tenant_id} nicht gefunden.")
            self._ensure_agency(tenant)

            endpoint = TenantWebhookEndpoint(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                target_url=clean_url,
                signing_secret_encrypted=encrypted_secret,
                events=clean_events,
                is_active=True,
                created_at=now,
                updated_at=now,
            )
            self._db.add(endpoint)
            self._db.commit()
            self._db.refresh(endpoint)
            self._db.expunge(endpoint)
            return CreatedWebhookSecret(
                endpoint=endpoint,
                plaintext_signing_secret=raw_secret,
            )
        finally:
            clear_session_rls_context(self._db)

    def list_webhook_endpoints(
        self,
        *,
        tenant_id: uuid.UUID,
    ) -> list[TenantWebhookEndpoint]:
        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            tenant = self._db.get(Tenant, tenant_id)
            if tenant is None:
                raise LookupError(f"Tenant {tenant_id} nicht gefunden.")
            self._ensure_agency(tenant)

            rows = list(
                self._db.execute(
                    select(TenantWebhookEndpoint)
                    .where(TenantWebhookEndpoint.tenant_id == tenant_id)
                    .order_by(TenantWebhookEndpoint.created_at.desc())
                )
                .scalars()
                .all()
            )
            for r in rows:
                self._db.expunge(r)
            return rows
        finally:
            clear_session_rls_context(self._db)

    def delete_webhook_endpoint(
        self,
        *,
        tenant_id: uuid.UUID,
        acting_role: str,
        webhook_id: uuid.UUID,
    ) -> None:
        self._ensure_owner(acting_role)
        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            tenant = self._db.get(Tenant, tenant_id)
            if tenant is None:
                raise LookupError(f"Tenant {tenant_id} nicht gefunden.")
            self._ensure_agency(tenant)

            row = self._db.execute(
                select(TenantWebhookEndpoint).where(
                    TenantWebhookEndpoint.id == webhook_id,
                    TenantWebhookEndpoint.tenant_id == tenant_id,
                )
            ).scalar_one_or_none()
            if row is None:
                raise LookupError(f"Webhook {webhook_id} nicht gefunden.")
            self._db.delete(row)
            self._db.commit()
        finally:
            clear_session_rls_context(self._db)

    async def enqueue_event_for_tenant(
        self,
        *,
        tenant_id: uuid.UUID,
        event_type: str,
        event_data: dict[str, Any],
        queue: RedisJobQueue | None,
    ) -> int:
        if queue is None:
            return 0

        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            tenant = self._db.get(Tenant, tenant_id)
            if tenant is None or (tenant.plan_tier != "agency" and not tenant.is_system_admin):
                return 0

            endpoints = (
                self._db.execute(
                    select(TenantWebhookEndpoint).where(
                        TenantWebhookEndpoint.tenant_id == tenant_id,
                        TenantWebhookEndpoint.is_active.is_(True),
                    )
                )
                .scalars()
                .all()
            )
            matching_ids = [
                ep.id
                for ep in endpoints
                if event_type in (ep.events or [])
            ]
        finally:
            clear_session_rls_context(self._db)

        enqueued = 0
        for wid in matching_ids:
            await queue.enqueue(
                "saas.deliver_webhook",
                {
                    "tenant_id": str(tenant_id),
                    "webhook_id": str(wid),
                    "event_type": event_type,
                    "data": event_data,
                },
                max_attempts=settings.worker_max_job_attempts,
            )
            enqueued += 1
        return enqueued

    async def deliver_webhook(
        self,
        *,
        tenant_id: uuid.UUID,
        webhook_id: uuid.UUID,
        event_type: str,
        event_data: dict[str, Any],
    ) -> bool:
        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            tenant = self._db.get(Tenant, tenant_id)
            endpoint = self._db.execute(
                select(TenantWebhookEndpoint).where(
                    TenantWebhookEndpoint.id == webhook_id,
                    TenantWebhookEndpoint.tenant_id == tenant_id,
                )
            ).scalar_one_or_none()
            if (
                tenant is None
                or (tenant.plan_tier != "agency" and not tenant.is_system_admin)
                or endpoint is None
                or not endpoint.is_active
            ):
                return False

            target_url = endpoint.target_url
            raw_secret = self._vault.decrypt_secret(endpoint.signing_secret_encrypted)
        finally:
            clear_session_rls_context(self._db)

        # SSRF-Revalidierung unmittelbar vor dem ausgehenden HTTP-Call (DNS-Rebinding-Schutz)
        self._validate_webhook_url(target_url)

        ts = int(time.time())
        envelope = {
            "event": event_type,
            "tenant_id": str(tenant_id),
            "timestamp": ts,
            "data": event_data,
        }
        body_bytes = json.dumps(envelope, separators=(",", ":"), sort_keys=True).encode(
            "utf-8"
        )
        sig = hmac.new(
            raw_secret.encode("utf-8"),
            f"{ts}.".encode("ascii") + body_bytes,
            hashlib.sha256,
        ).hexdigest()

        headers = {
            "Content-Type": "application/json",
            "User-Agent": "FLI-SaaS-Webhook/1.0",
            "X-FLI-Event": event_type,
            "X-FLI-Signature": f"t={ts},v1={sig}",
        }

        now = datetime.now(timezone.utc)
        err_msg: str | None = None
        try:
            async with httpx.AsyncClient(
                timeout=10.0,
                follow_redirects=False,
                transport=self._transport,
            ) as client:
                resp = await client.post(target_url, content=body_bytes, headers=headers)
                if resp.status_code >= 400:
                    err_msg = f"HTTP {resp.status_code}"
        except httpx.HTTPError as exc:
            err_msg = str(exc)[:300]

        bind_session_rls_context(self._db, tenant_id, enforce_role=True)
        try:
            ep_upd = self._db.get(TenantWebhookEndpoint, webhook_id)
            if ep_upd is not None:
                ep_upd.last_triggered_at = now
                ep_upd.last_error = err_msg
                ep_upd.updated_at = now
                self._db.commit()
        finally:
            clear_session_rls_context(self._db)

        if err_msg is not None:
            raise RuntimeError(f"Webhook-Zustellung fehlgeschlagen: {err_msg}")
        return True
