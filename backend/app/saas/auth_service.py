from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import secrets
import uuid

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.auth.auth_service import AuthConflictError, AuthError, AuthRateLimitError
from app.auth.mailer import is_smtp_configured, send_password_reset_email
from app.auth.security import (
    ACCOUNT_LOCKOUT_MINUTES,
    DUMMY_PASSWORD_HASH,
    MAX_FAILED_LOGIN_ATTEMPTS,
    PASSWORD_RESET_TTL_MINUTES,
    SESSION_TTL_DAYS,
    hash_password,
    hash_session_token,
    needs_password_rehash,
    summarize_user_agent,
    validate_password_strength,
    verify_password,
)
from app.core.config import settings
from app.db.models.saas_models import (
    FREE_PLAN_DAILY_LIVE_SEARCH_LIMIT,
    Tenant,
    TenantApiKey,
    TenantPasswordResetToken,
    TenantUser,
    TenantUserSession,
)
from app.db.rls import (
    bind_session_rls_context,
    clear_session_rls_context,
    resolve_auth_target_by_api_key_hash,
    resolve_auth_target_by_email,
    resolve_auth_target_by_reset_hash,
    resolve_auth_target_by_session_hash,
)
from app.dtos.saas import SaasForgotPasswordResponse, SaasSessionRead
from app.saas.agency_service import API_KEY_PREFIX
from app.scoring.icp_profile import build_default_weber_simon_config

SAAS_SESSION_COOKIE_NAME = "fli_saas_session"


@dataclass(frozen=True)
class TenantAuthContext:
    tenant_id: uuid.UUID
    tenant_name: str
    plan_tier: str
    credit_balance: int
    daily_live_search_limit: int
    is_system_admin: bool
    user_id: uuid.UUID
    email: str
    full_name: str | None
    role: str
    session_id: uuid.UUID
    created_at: datetime | None = None
    last_login_at: datetime | None = None
    password_changed_at: datetime | None = None


class SaasAuthService:
    """
    Mandantenfähiger Authentifizierungs-Service auf dem neuen 3-Ebenen-UUID-Schema
    unter strikter Durchsetzung von PostgreSQL Row-Level Security (fli_rls_user).
    """

    def __init__(self, db: Session) -> None:
        self._db = db

    @staticmethod
    def _normalize_email(raw_email: str) -> str:
        cleaned = raw_email.strip().lower()
        if (
            not cleaned
            or " " in cleaned
            or "@" not in cleaned
            or "." not in cleaned.split("@", 1)[-1]
        ):
            raise AuthError("Bitte eine gültige E-Mail-Adresse eingeben.")
        local_part, domain_part = cleaned.split("@", 1)
        if not local_part or domain_part.startswith(".") or domain_part.endswith("."):
            raise AuthError("Bitte eine gültige E-Mail-Adresse eingeben.")
        return cleaned

    @staticmethod
    def _to_context(
        tenant: Tenant,
        user: TenantUser,
        session_id: uuid.UUID,
    ) -> TenantAuthContext:
        return TenantAuthContext(
            tenant_id=tenant.id,
            tenant_name=tenant.name,
            plan_tier=tenant.plan_tier,
            credit_balance=tenant.credit_balance,
            daily_live_search_limit=tenant.daily_live_search_limit,
            is_system_admin=tenant.is_system_admin,
            user_id=user.id,
            email=user.email,
            full_name=user.full_name,
            role=user.role,
            session_id=session_id,
            created_at=user.created_at,
            last_login_at=user.last_login_at,
            password_changed_at=user.password_changed_at,
        )

    def _create_session_row(
        self,
        *,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        now: datetime,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> tuple[str, uuid.UUID]:
        raw_token = secrets.token_urlsafe(32)
        sess = TenantUserSession(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            user_id=user_id,
            token_hash=hash_session_token(raw_token),
            ip_address=(ip_address or "").strip()[:64] or None,
            user_agent=(user_agent or "").strip()[:255] or None,
            last_used_at=now,
            expires_at=now + timedelta(days=SESSION_TTL_DAYS),
            created_at=now,
        )
        self._db.add(sess)
        self._db.flush()
        return raw_token, sess.id

    def register_tenant_and_owner(
        self,
        *,
        email: str,
        password: str,
        full_name: str,
        tenant_name: str,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> tuple[TenantAuthContext, str]:
        clean_email = self._normalize_email(email)
        try:
            validate_password_strength(password, email=clean_email)
        except ValueError as exc:
            raise AuthError(str(exc)) from exc

        clean_name = full_name.strip()
        if len(clean_name) < 2:
            raise AuthError("Bitte einen gültigen Namen eingeben (mind. 2 Zeichen).")

        clean_tenant = tenant_name.strip()
        if len(clean_tenant) < 2:
            raise AuthError("Bitte einen gültigen Firmen-/Mandantennamen eingeben.")

        bind_session_rls_context(self._db, None, enforce_role=True)
        try:
            if resolve_auth_target_by_email(self._db, clean_email) is not None:
                raise AuthConflictError(
                    "Für diese E-Mail-Adresse existiert bereits ein Konto."
                )

            now = datetime.now(timezone.utc)
            new_tenant_id = uuid.uuid4()
            new_user_id = uuid.uuid4()

            bind_session_rls_context(self._db, new_tenant_id, enforce_role=True)

            tenant = Tenant(
                id=new_tenant_id,
                name=clean_tenant,
                plan_tier="free",
                credit_balance=0,
                daily_live_search_limit=FREE_PLAN_DAILY_LIVE_SEARCH_LIMIT,
                icp_weights=build_default_weber_simon_config().model_dump(mode="json"),
                is_system_admin=False,
                created_at=now,
                updated_at=now,
            )
            self._db.add(tenant)
            self._db.flush()

            owner = TenantUser(
                id=new_user_id,
                tenant_id=new_tenant_id,
                email=clean_email,
                full_name=clean_name,
                password_hash=hash_password(password),
                role="owner",
                is_active=True,
                failed_login_attempts=0,
                last_login_at=now,
                password_changed_at=now,
                created_at=now,
                updated_at=now,
            )
            self._db.add(owner)
            self._db.flush()

            raw_token, session_id = self._create_session_row(
                tenant_id=new_tenant_id,
                user_id=new_user_id,
                now=now,
                ip_address=ip_address,
                user_agent=user_agent,
            )
            self._db.commit()
            self._db.refresh(tenant)
            self._db.refresh(owner)
            return self._to_context(tenant, owner, session_id), raw_token
        finally:
            clear_session_rls_context(self._db)

    def login(
        self,
        *,
        email: str,
        password: str,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> tuple[TenantAuthContext, str]:
        clean_email = self._normalize_email(email)
        now = datetime.now(timezone.utc)

        bind_session_rls_context(self._db, None, enforce_role=True)
        try:
            resolved = resolve_auth_target_by_email(self._db, clean_email)
            if resolved is None or not resolved.is_active:
                verify_password(password, DUMMY_PASSWORD_HASH)
                raise AuthError("E-Mail oder Passwort ist falsch.")

            bind_session_rls_context(self._db, resolved.tenant_id, enforce_role=True)
            user = self._db.execute(
                select(TenantUser)
                .where(TenantUser.id == resolved.user_id)
                .with_for_update()
            ).scalar_one_or_none()
            tenant = self._db.get(Tenant, resolved.tenant_id)
            if user is None or tenant is None or not user.is_active:
                verify_password(password, DUMMY_PASSWORD_HASH)
                raise AuthError("E-Mail oder Passwort ist falsch.")

            if user.locked_until is not None and user.locked_until > now:
                verify_password(password, DUMMY_PASSWORD_HASH)
                remaining = max(1, int((user.locked_until - now).total_seconds()))
                raise AuthRateLimitError(
                    "Konto wegen zu vieler Fehlversuche vorübergehend gesperrt.",
                    retry_after_seconds=remaining,
                )

            if not verify_password(password, user.password_hash):
                if user.locked_until is not None and user.locked_until <= now:
                    user.failed_login_attempts = 0
                    user.locked_until = None
                user.failed_login_attempts = (user.failed_login_attempts or 0) + 1
                user.updated_at = now
                if user.failed_login_attempts >= MAX_FAILED_LOGIN_ATTEMPTS:
                    user.locked_until = now + timedelta(minutes=ACCOUNT_LOCKOUT_MINUTES)
                    self._db.commit()
                    raise AuthRateLimitError(
                        f"Konto wurde für {ACCOUNT_LOCKOUT_MINUTES} Minuten gesperrt.",
                        retry_after_seconds=ACCOUNT_LOCKOUT_MINUTES * 60,
                    )
                self._db.commit()
                raise AuthError("E-Mail oder Passwort ist falsch.")

            user.failed_login_attempts = 0
            user.locked_until = None
            user.last_login_at = now
            user.updated_at = now
            if needs_password_rehash(user.password_hash):
                user.password_hash = hash_password(password)

            self._db.execute(
                delete(TenantUserSession).where(
                    TenantUserSession.tenant_id == tenant.id,
                    TenantUserSession.expires_at <= now,
                )
            )
            raw_token, session_id = self._create_session_row(
                tenant_id=tenant.id,
                user_id=user.id,
                now=now,
                ip_address=ip_address,
                user_agent=user_agent,
            )
            self._db.commit()
            self._db.refresh(tenant)
            self._db.refresh(user)
            return self._to_context(tenant, user, session_id), raw_token
        finally:
            clear_session_rls_context(self._db)

    def authenticate_token(self, raw_token: str | None) -> TenantAuthContext | None:
        if not raw_token or not raw_token.strip():
            return None
        cleaned = raw_token.strip()
        if cleaned.startswith(API_KEY_PREFIX):
            return self._authenticate_api_key(cleaned)

        token_hash = hash_session_token(cleaned)
        now = datetime.now(timezone.utc)

        bind_session_rls_context(self._db, None, enforce_role=True)
        try:
            resolved = resolve_auth_target_by_session_hash(self._db, token_hash)
            if resolved is None or resolved.expires_at <= now:
                return None

            bind_session_rls_context(self._db, resolved.tenant_id, enforce_role=True)
            row = self._db.execute(
                select(Tenant, TenantUser, TenantUserSession)
                .join(TenantUser, TenantUser.tenant_id == Tenant.id)
                .join(TenantUserSession, TenantUserSession.user_id == TenantUser.id)
                .where(
                    Tenant.id == resolved.tenant_id,
                    TenantUser.id == resolved.user_id,
                    TenantUserSession.id == resolved.session_id,
                    TenantUserSession.expires_at > now,
                    TenantUser.is_active.is_(True),
                )
            ).first()
            if row is None:
                return None

            tenant, user, sess = row
            if (now - sess.last_used_at).total_seconds() >= 300:
                sess.last_used_at = now
                half_ttl = timedelta(days=SESSION_TTL_DAYS) / 2
                if (sess.expires_at - now) < half_ttl:
                    sess.expires_at = now + timedelta(days=SESSION_TTL_DAYS)
                self._db.commit()
                self._db.refresh(tenant)
                self._db.refresh(user)
            return self._to_context(tenant, user, sess.id)
        finally:
            clear_session_rls_context(self._db)

    def _authenticate_api_key(self, raw_api_key: str) -> TenantAuthContext | None:
        key_hash = hash_session_token(raw_api_key)
        now = datetime.now(timezone.utc)

        bind_session_rls_context(self._db, None, enforce_role=True)
        try:
            resolved = resolve_auth_target_by_api_key_hash(self._db, key_hash)
            if resolved is None or resolved.revoked_at is not None:
                return None

            bind_session_rls_context(self._db, resolved.tenant_id, enforce_role=True)
            tenant = self._db.get(Tenant, resolved.tenant_id)
            key_row = self._db.get(TenantApiKey, resolved.api_key_id)
            if (
                tenant is None
                or (tenant.plan_tier != "agency" and not tenant.is_system_admin)
                or key_row is None
                or key_row.revoked_at is not None
            ):
                return None

            user: TenantUser | None = None
            if resolved.created_by_user_id is not None:
                candidate = self._db.get(TenantUser, resolved.created_by_user_id)
                if candidate is not None and candidate.is_active:
                    user = candidate
            if user is None:
                user = self._db.execute(
                    select(TenantUser)
                    .where(
                        TenantUser.tenant_id == tenant.id,
                        TenantUser.is_active.is_(True),
                    )
                    .order_by(TenantUser.created_at.asc())
                    .limit(1)
                ).scalar_one_or_none()
            if user is None:
                return None

            if (
                key_row.last_used_at is None
                or (now - key_row.last_used_at).total_seconds() >= 300
            ):
                key_row.last_used_at = now
                self._db.commit()
                self._db.refresh(tenant)
                self._db.refresh(user)

            return self._to_context(tenant, user, key_row.id)
        finally:
            clear_session_rls_context(self._db)

    def logout(self, raw_token: str | None) -> None:
        if not raw_token or not raw_token.strip():
            return
        token_hash = hash_session_token(raw_token.strip())
        bind_session_rls_context(self._db, None, enforce_role=True)
        try:
            resolved = resolve_auth_target_by_session_hash(self._db, token_hash)
            if resolved is None:
                return
            bind_session_rls_context(self._db, resolved.tenant_id, enforce_role=True)
            self._db.execute(
                delete(TenantUserSession).where(
                    TenantUserSession.id == resolved.session_id,
                    TenantUserSession.tenant_id == resolved.tenant_id,
                )
            )
            self._db.commit()
        finally:
            clear_session_rls_context(self._db)

    def update_profile(
        self,
        *,
        ctx: TenantAuthContext,
        full_name: str,
        tenant_name: str | None = None,
    ) -> TenantAuthContext:
        clean_name = full_name.strip()
        if len(clean_name) < 2:
            raise AuthError("Bitte einen gültigen Namen eingeben (mind. 2 Zeichen).")

        now = datetime.now(timezone.utc)
        bind_session_rls_context(self._db, ctx.tenant_id, enforce_role=True)
        try:
            tenant = self._db.get(Tenant, ctx.tenant_id)
            user = self._db.get(TenantUser, ctx.user_id)
            if tenant is None or user is None:
                raise AuthError("Benutzerkonto nicht gefunden.")

            user.full_name = clean_name
            user.updated_at = now

            if tenant_name is not None and tenant_name.strip():
                if ctx.role != "owner":
                    raise AuthError("Nur Mandanten-Owner dürfen den Firmennamen ändern.")
                clean_tenant = tenant_name.strip()
                if len(clean_tenant) < 2:
                    raise AuthError("Firmenname muss mindestens 2 Zeichen lang sein.")
                tenant.name = clean_tenant
                tenant.updated_at = now

            self._db.commit()
            self._db.refresh(tenant)
            self._db.refresh(user)
            return self._to_context(tenant, user, ctx.session_id)
        finally:
            clear_session_rls_context(self._db)

    def change_email(
        self,
        *,
        ctx: TenantAuthContext,
        new_email: str,
        current_password: str,
    ) -> TenantAuthContext:
        clean_email = self._normalize_email(new_email)
        now = datetime.now(timezone.utc)

        bind_session_rls_context(self._db, None, enforce_role=True)
        try:
            existing = resolve_auth_target_by_email(self._db, clean_email)
            if existing is not None and existing.user_id != ctx.user_id:
                raise AuthConflictError(
                    "Diese E-Mail-Adresse wird bereits von einem anderen Konto verwendet."
                )

            bind_session_rls_context(self._db, ctx.tenant_id, enforce_role=True)
            tenant = self._db.get(Tenant, ctx.tenant_id)
            user = self._db.execute(
                select(TenantUser)
                .where(TenantUser.id == ctx.user_id)
                .with_for_update()
            ).scalar_one_or_none()
            if tenant is None or user is None:
                raise AuthError("Benutzerkonto nicht gefunden.")

            if not verify_password(current_password, user.password_hash):
                raise AuthError("Das aktuelle Passwort ist falsch.")

            user.email = clean_email
            user.updated_at = now
            self._db.commit()
            self._db.refresh(tenant)
            self._db.refresh(user)
            return self._to_context(tenant, user, ctx.session_id)
        finally:
            clear_session_rls_context(self._db)

    def change_password(
        self,
        *,
        ctx: TenantAuthContext,
        current_password: str,
        new_password: str,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> str:
        now = datetime.now(timezone.utc)
        bind_session_rls_context(self._db, ctx.tenant_id, enforce_role=True)
        try:
            user = self._db.execute(
                select(TenantUser)
                .where(TenantUser.id == ctx.user_id)
                .with_for_update()
            ).scalar_one_or_none()
            if user is None:
                raise AuthError("Benutzerkonto nicht gefunden.")

            if not verify_password(current_password, user.password_hash):
                raise AuthError("Das aktuelle Passwort ist falsch.")
            if current_password == new_password:
                raise AuthError(
                    "Das neue Passwort muss sich vom bisherigen Passwort unterscheiden."
                )
            try:
                validate_password_strength(new_password, email=user.email)
            except ValueError as exc:
                raise AuthError(str(exc)) from exc

            user.password_hash = hash_password(new_password)
            user.password_changed_at = now
            user.updated_at = now

            self._db.execute(
                delete(TenantUserSession).where(
                    TenantUserSession.user_id == user.id,
                    TenantUserSession.tenant_id == ctx.tenant_id,
                )
            )
            raw_token, _ = self._create_session_row(
                tenant_id=ctx.tenant_id,
                user_id=user.id,
                now=now,
                ip_address=ip_address,
                user_agent=user_agent,
            )
            self._db.commit()
            return raw_token
        finally:
            clear_session_rls_context(self._db)

    def request_password_reset(
        self,
        *,
        email: str,
        base_url: str,
    ) -> SaasForgotPasswordResponse:
        generic_msg = (
            "Falls ein Konto für diese E-Mail existiert, wurde ein Link zum "
            "Zurücksetzen des Passworts versendet."
        )
        try:
            clean_email = self._normalize_email(email)
        except AuthError:
            return SaasForgotPasswordResponse(message=generic_msg)

        now = datetime.now(timezone.utc)
        bind_session_rls_context(self._db, None, enforce_role=True)
        try:
            resolved = resolve_auth_target_by_email(self._db, clean_email)
            if resolved is None or not resolved.is_active:
                return SaasForgotPasswordResponse(message=generic_msg)

            bind_session_rls_context(self._db, resolved.tenant_id, enforce_role=True)
            user = self._db.get(TenantUser, resolved.user_id)
            if user is None or not user.is_active:
                return SaasForgotPasswordResponse(message=generic_msg)

            self._db.execute(
                delete(TenantPasswordResetToken).where(
                    TenantPasswordResetToken.user_id == user.id,
                    TenantPasswordResetToken.tenant_id == resolved.tenant_id,
                )
            )
            raw_token = secrets.token_urlsafe(32)
            reset_row = TenantPasswordResetToken(
                id=uuid.uuid4(),
                tenant_id=resolved.tenant_id,
                user_id=user.id,
                token_hash=hash_session_token(raw_token),
                expires_at=now + timedelta(minutes=PASSWORD_RESET_TTL_MINUTES),
                created_at=now,
            )
            self._db.add(reset_row)
            self._db.commit()

            reset_url = f"{base_url.rstrip('/')}/dashboard?reset_token={raw_token}"
            sent = send_password_reset_email(
                to_email=user.email,
                full_name=user.full_name or "",
                reset_url=reset_url,
                expires_minutes=PASSWORD_RESET_TTL_MINUTES,
            )
            dev_token: str | None = None
            if not sent and not is_smtp_configured() and settings.app_env.strip().lower() in {
                "local",
                "dev",
                "development",
                "test",
                "ci",
            }:
                dev_token = raw_token

            return SaasForgotPasswordResponse(
                message=generic_msg,
                dev_reset_token=dev_token,
            )
        finally:
            clear_session_rls_context(self._db)

    def reset_password(self, *, raw_token: str, new_password: str) -> None:
        cleaned = raw_token.strip()
        if not cleaned:
            raise AuthError("Ungültiger oder abgelaufener Reset-Token.")

        token_hash = hash_session_token(cleaned)
        now = datetime.now(timezone.utc)
        bind_session_rls_context(self._db, None, enforce_role=True)
        try:
            resolved = resolve_auth_target_by_reset_hash(self._db, token_hash)
            if (
                resolved is None
                or resolved.used_at is not None
                or resolved.expires_at <= now
            ):
                raise AuthError("Ungültiger oder abgelaufener Reset-Token.")

            bind_session_rls_context(self._db, resolved.tenant_id, enforce_role=True)
            reset_row = self._db.execute(
                select(TenantPasswordResetToken)
                .where(TenantPasswordResetToken.id == resolved.reset_id)
                .with_for_update()
            ).scalar_one_or_none()
            user = self._db.execute(
                select(TenantUser)
                .where(TenantUser.id == resolved.user_id)
                .with_for_update()
            ).scalar_one_or_none()
            if (
                reset_row is None
                or reset_row.used_at is not None
                or reset_row.expires_at <= now
                or user is None
                or not user.is_active
            ):
                raise AuthError("Ungültiger oder abgelaufener Reset-Token.")

            try:
                validate_password_strength(new_password, email=user.email)
            except ValueError as exc:
                raise AuthError(str(exc)) from exc

            reset_row.used_at = now
            user.password_hash = hash_password(new_password)
            user.password_changed_at = now
            user.failed_login_attempts = 0
            user.locked_until = None
            user.updated_at = now

            self._db.execute(
                delete(TenantUserSession).where(
                    TenantUserSession.user_id == user.id,
                    TenantUserSession.tenant_id == resolved.tenant_id,
                )
            )
            self._db.commit()
        finally:
            clear_session_rls_context(self._db)

    def list_sessions(self, *, ctx: TenantAuthContext) -> list[SaasSessionRead]:
        now = datetime.now(timezone.utc)
        bind_session_rls_context(self._db, ctx.tenant_id, enforce_role=True)
        try:
            rows = (
                self._db.execute(
                    select(TenantUserSession)
                    .where(
                        TenantUserSession.tenant_id == ctx.tenant_id,
                        TenantUserSession.user_id == ctx.user_id,
                        TenantUserSession.expires_at > now,
                    )
                    .order_by(TenantUserSession.last_used_at.desc())
                )
                .scalars()
                .all()
            )
            return [
                SaasSessionRead(
                    id=s.id,
                    device_label=summarize_user_agent(s.user_agent),
                    ip_address=s.ip_address,
                    user_agent=s.user_agent,
                    is_current=(s.id == ctx.session_id),
                    last_used_at=s.last_used_at,
                    expires_at=s.expires_at,
                    created_at=s.created_at,
                )
                for s in rows
            ]
        finally:
            clear_session_rls_context(self._db)

    def revoke_session(
        self,
        *,
        ctx: TenantAuthContext,
        session_id: uuid.UUID,
    ) -> bool:
        bind_session_rls_context(self._db, ctx.tenant_id, enforce_role=True)
        try:
            row = self._db.execute(
                select(TenantUserSession).where(
                    TenantUserSession.id == session_id,
                    TenantUserSession.user_id == ctx.user_id,
                    TenantUserSession.tenant_id == ctx.tenant_id,
                )
            ).scalar_one_or_none()
            if row is None:
                raise LookupError("Sitzung nicht gefunden.")
            was_current = row.id == ctx.session_id
            self._db.delete(row)
            self._db.commit()
            return was_current
        finally:
            clear_session_rls_context(self._db)

    def revoke_other_sessions(self, *, ctx: TenantAuthContext) -> int:
        bind_session_rls_context(self._db, ctx.tenant_id, enforce_role=True)
        try:
            res = self._db.execute(
                delete(TenantUserSession).where(
                    TenantUserSession.tenant_id == ctx.tenant_id,
                    TenantUserSession.user_id == ctx.user_id,
                    TenantUserSession.id != ctx.session_id,
                )
            )
            self._db.commit()
            return int(res.rowcount or 0)
        finally:
            clear_session_rls_context(self._db)

    def delete_account(
        self,
        *,
        ctx: TenantAuthContext,
        current_password: str,
    ) -> None:
        bind_session_rls_context(self._db, ctx.tenant_id, enforce_role=True)
        try:
            tenant = self._db.get(Tenant, ctx.tenant_id)
            user = self._db.execute(
                select(TenantUser)
                .where(TenantUser.id == ctx.user_id)
                .with_for_update()
            ).scalar_one_or_none()
            if tenant is None or user is None:
                raise AuthError("Benutzerkonto nicht gefunden.")

            if not verify_password(current_password, user.password_hash):
                raise AuthError("Das aktuelle Passwort ist falsch.")

            if tenant.is_system_admin and ctx.role == "owner":
                raise AuthError(
                    "Das primäre System-Admin-Mandantenkonto ist vor versehentlicher Löschung geschützt."
                )

            if ctx.role == "owner":
                self._db.delete(tenant)
            else:
                self._db.delete(user)
            self._db.commit()
        finally:
            clear_session_rls_context(self._db)
