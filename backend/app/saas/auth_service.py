from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import secrets
import uuid

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.auth.auth_service import AuthConflictError, AuthError, AuthRateLimitError
from app.auth.security import (
    ACCOUNT_LOCKOUT_MINUTES,
    DUMMY_PASSWORD_HASH,
    MAX_FAILED_LOGIN_ATTEMPTS,
    SESSION_TTL_DAYS,
    hash_password,
    hash_session_token,
    needs_password_rehash,
    validate_password_strength,
    verify_password,
)
from app.db.models.saas_models import (
    FREE_PLAN_DAILY_LIVE_SEARCH_LIMIT,
    Tenant,
    TenantApiKey,
    TenantUser,
    TenantUserSession,
)
from app.db.rls import (
    bind_session_rls_context,
    clear_session_rls_context,
    resolve_auth_target_by_api_key_hash,
    resolve_auth_target_by_email,
    resolve_auth_target_by_session_hash,
)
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
                or tenant.plan_tier != "agency"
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
