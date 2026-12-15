from datetime import datetime, timedelta, timezone
import logging
import secrets
import uuid

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.auth.integration_service import IntegrationService
from app.auth.mailer import is_smtp_configured, send_password_reset_email
from app.auth.security import (
    ACCOUNT_LOCKOUT_MINUTES,
    DUMMY_PASSWORD_HASH,
    MAX_FAILED_LOGIN_ATTEMPTS,
    PASSWORD_RESET_TTL_MINUTES,
    RESET_REQUEST_COOLDOWN_SECONDS,
    SESSION_TTL_DAYS,
    hash_password,
    hash_session_token,
    needs_password_rehash,
    summarize_user_agent,
    validate_password_strength,
    verify_password,
)
from app.core.config import settings
from app.db.models.auth_models import PasswordResetToken, User, UserSession
from app.dtos.auth import (
    ChangeEmailRequest,
    ChangePasswordRequest,
    DeleteAccountRequest,
    ForgotPasswordRequest,
    ForgotPasswordResponse,
    LoginRequest,
    ProfileUpdateRequest,
    RegisterRequest,
    ResetPasswordRequest,
    UserRead,
    UserSessionRead,
)
from app.dtos.integrations import IntegrationRead, IntegrationUpdate

logger = logging.getLogger("fli.auth")


class AuthError(ValueError):
    pass


class AuthConflictError(ValueError):
    pass


class AuthRateLimitError(ValueError):
    def __init__(self, message: str, *, retry_after_seconds: int = 60) -> None:
        super().__init__(message)
        self.retry_after_seconds = max(1, retry_after_seconds)


class AuthService:
    def __init__(self, db: Session) -> None:
        self._db = db
        self._integrations = IntegrationService(db)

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
    def _validate_password(password: str, *, email: str | None = None) -> None:
        try:
            validate_password_strength(password, email=email)
        except ValueError as exc:
            raise AuthError(str(exc)) from exc

    def _prune_expired_tokens(self, *, now: datetime) -> None:
        self._db.execute(delete(UserSession).where(UserSession.expires_at <= now))
        self._db.execute(
            delete(PasswordResetToken).where(PasswordResetToken.expires_at <= now)
        )

    def register(
        self,
        payload: RegisterRequest,
        *,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> tuple[UserRead, str]:
        email = self._normalize_email(payload.email)
        self._validate_password(payload.password, email=email)

        existing = self._db.execute(
            select(User).where(User.email == email)
        ).scalar_one_or_none()
        if existing is not None:
            raise AuthConflictError("Für diese E-Mail-Adresse existiert bereits ein Konto.")

        full_name = payload.full_name.strip()
        if len(full_name) < 2:
            raise AuthError("Bitte einen gültigen Namen eingeben (mind. 2 Zeichen).")

        now = datetime.now(timezone.utc)
        user = User(
            email=email,
            full_name=full_name,
            company_name=(payload.company_name or "").strip() or None,
            password_hash=hash_password(payload.password),
            is_active=True,
            failed_login_attempts=0,
            locked_until=None,
            last_login_at=now,
            password_changed_at=now,
            created_at=now,
            updated_at=now,
        )
        self._db.add(user)
        self._db.flush()

        raw_token = self._create_session(
            user.id,
            now=now,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        self._db.commit()
        self._db.refresh(user)
        return UserRead.model_validate(user), raw_token

    def login(
        self,
        payload: LoginRequest,
        *,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> tuple[UserRead, str]:
        email = self._normalize_email(payload.email)
        now = datetime.now(timezone.utc)
        user = self._db.execute(
            select(User).where(User.email == email, User.is_active.is_(True))
        ).scalar_one_or_none()

        if user is None:
            verify_password(payload.password, DUMMY_PASSWORD_HASH)
            raise AuthError("E-Mail oder Passwort ist falsch.")

        if user.locked_until is not None and user.locked_until > now:
            verify_password(payload.password, DUMMY_PASSWORD_HASH)
            remaining = max(1, int((user.locked_until - now).total_seconds()))
            mins = max(1, (remaining + 59) // 60)
            raise AuthRateLimitError(
                f"Konto wegen zu vieler Fehlversuche vorübergehend gesperrt. "
                f"Bitte in ca. {mins} Min. erneut versuchen oder Passwort zurücksetzen.",
                retry_after_seconds=remaining,
            )

        if not verify_password(payload.password, user.password_hash):
            if user.locked_until is not None and user.locked_until <= now:
                user.failed_login_attempts = 0
                user.locked_until = None

            user.failed_login_attempts = (user.failed_login_attempts or 0) + 1
            user.updated_at = now
            if user.failed_login_attempts >= MAX_FAILED_LOGIN_ATTEMPTS:
                user.locked_until = now + timedelta(minutes=ACCOUNT_LOCKOUT_MINUTES)
                self._db.commit()
                raise AuthRateLimitError(
                    f"Zu viele fehlgeschlagene Anmeldeversuche. "
                    f"Das Konto wurde zum Schutz für {ACCOUNT_LOCKOUT_MINUTES} Minuten gesperrt.",
                    retry_after_seconds=ACCOUNT_LOCKOUT_MINUTES * 60,
                )
            self._db.commit()
            raise AuthError("E-Mail oder Passwort ist falsch.")

        user.failed_login_attempts = 0
        user.locked_until = None
        user.last_login_at = now
        user.updated_at = now
        if needs_password_rehash(user.password_hash):
            user.password_hash = hash_password(payload.password)

        self._prune_expired_tokens(now=now)
        raw_token = self._create_session(
            user.id,
            now=now,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        self._db.commit()
        self._db.refresh(user)
        return UserRead.model_validate(user), raw_token

    def _create_session(
        self,
        user_id: int,
        *,
        now: datetime,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> str:
        raw_token = secrets.token_urlsafe(32)
        clean_ip = (ip_address or "").strip()[:64] or None
        clean_ua = (user_agent or "").strip()[:255] or None
        sess = UserSession(
            user_id=user_id,
            token_hash=hash_session_token(raw_token),
            ip_address=clean_ip,
            user_agent=clean_ua,
            last_used_at=now,
            expires_at=now + timedelta(days=SESSION_TTL_DAYS),
            created_at=now,
        )
        self._db.add(sess)
        self._db.flush()
        return raw_token

    def logout(self, raw_token: str | None) -> None:
        if not raw_token:
            return
        token_hash = hash_session_token(raw_token)
        self._db.execute(
            delete(UserSession).where(UserSession.token_hash == token_hash)
        )
        self._db.commit()

    def get_user_by_session_token(self, raw_token: str | None) -> User | None:
        if not raw_token:
            return None
        token_hash = hash_session_token(raw_token)
        now = datetime.now(timezone.utc)
        stmt = (
            select(User, UserSession)
            .join(UserSession, UserSession.user_id == User.id)
            .where(
                UserSession.token_hash == token_hash,
                UserSession.expires_at > now,
                User.is_active.is_(True),
            )
        )
        row = self._db.execute(stmt).first()
        if row is None:
            return None

        user, sess = row
        if (now - sess.last_used_at).total_seconds() >= 300:
            sess.last_used_at = now
            half_ttl = timedelta(days=SESSION_TTL_DAYS) / 2
            if (sess.expires_at - now) < half_ttl:
                sess.expires_at = now + timedelta(days=SESSION_TTL_DAYS)
            self._db.commit()
            self._db.refresh(user)
        return user

    def list_sessions(
        self,
        user: User,
        *,
        current_session_token: str | None = None,
    ) -> list[UserSessionRead]:
        now = datetime.now(timezone.utc)
        current_hash = (
            hash_session_token(current_session_token) if current_session_token else None
        )
        rows = list(
            self._db.execute(
                select(UserSession)
                .where(
                    UserSession.user_id == user.id,
                    UserSession.expires_at > now,
                )
                .order_by(UserSession.last_used_at.desc(), UserSession.id.desc())
            )
            .scalars()
            .all()
        )
        return [
            UserSessionRead(
                public_id=sess.public_id,
                device_label=summarize_user_agent(sess.user_agent),
                ip_address=sess.ip_address,
                user_agent=sess.user_agent,
                created_at=sess.created_at,
                last_used_at=sess.last_used_at,
                expires_at=sess.expires_at,
                is_current=bool(current_hash and sess.token_hash == current_hash),
            )
            for sess in rows
        ]

    def revoke_session(
        self,
        user: User,
        session_public_id: uuid.UUID,
        *,
        current_session_token: str | None = None,
    ) -> bool:
        sess = self._db.execute(
            select(UserSession).where(
                UserSession.user_id == user.id,
                UserSession.public_id == session_public_id,
            )
        ).scalar_one_or_none()
        if sess is None:
            raise LookupError("Sitzung nicht gefunden.")

        current_hash = (
            hash_session_token(current_session_token) if current_session_token else None
        )
        was_current = bool(current_hash and sess.token_hash == current_hash)
        self._db.delete(sess)
        self._db.commit()
        return was_current

    def revoke_other_sessions(
        self,
        user: User,
        *,
        current_session_token: str | None = None,
    ) -> int:
        if current_session_token:
            current_hash = hash_session_token(current_session_token)
            res = self._db.execute(
                delete(UserSession).where(
                    UserSession.user_id == user.id,
                    UserSession.token_hash != current_hash,
                )
            )
        else:
            res = self._db.execute(
                delete(UserSession).where(UserSession.user_id == user.id)
            )
        self._db.commit()
        return int(res.rowcount or 0)

    def update_profile(self, user: User, payload: ProfileUpdateRequest) -> UserRead:
        if payload.full_name is not None:
            cleaned_name = payload.full_name.strip()
            if len(cleaned_name) < 2:
                raise AuthError("Bitte einen gültigen Namen eingeben (mind. 2 Zeichen).")
            user.full_name = cleaned_name
        if payload.company_name is not None:
            user.company_name = payload.company_name.strip() or None
        user.updated_at = datetime.now(timezone.utc)
        self._db.commit()
        self._db.refresh(user)
        return UserRead.model_validate(user)

    def change_email(self, user: User, payload: ChangeEmailRequest) -> UserRead:
        if not verify_password(payload.current_password, user.password_hash):
            raise AuthError("Das aktuelle Passwort ist falsch.")

        new_email = self._normalize_email(payload.new_email)
        if new_email == user.email:
            return UserRead.model_validate(user)

        conflict = self._db.execute(
            select(User).where(User.email == new_email, User.id != user.id)
        ).scalar_one_or_none()
        if conflict is not None:
            raise AuthConflictError("Für diese E-Mail-Adresse existiert bereits ein Konto.")

        user.email = new_email
        user.updated_at = datetime.now(timezone.utc)
        self._db.commit()
        self._db.refresh(user)
        return UserRead.model_validate(user)

    def change_password(
        self,
        user: User,
        payload: ChangePasswordRequest,
        *,
        current_session_token: str | None = None,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> str:
        if not verify_password(payload.current_password, user.password_hash):
            raise AuthError("Das aktuelle Passwort ist falsch.")
        if verify_password(payload.new_password, user.password_hash):
            raise AuthError(
                "Das neue Passwort muss sich vom aktuellen Passwort unterscheiden."
            )
        self._validate_password(payload.new_password, email=user.email)

        now = datetime.now(timezone.utc)
        user.password_hash = hash_password(payload.new_password)
        user.password_changed_at = now
        user.failed_login_attempts = 0
        user.locked_until = None
        user.updated_at = now

        # Rotiert auch das aktuelle Session-Token (Schutz gegen Session-Hijacking)
        self._db.execute(delete(UserSession).where(UserSession.user_id == user.id))
        self._db.execute(
            delete(PasswordResetToken).where(
                PasswordResetToken.user_id == user.id,
                PasswordResetToken.used_at.is_(None),
            )
        )
        rotated_token = self._create_session(
            user.id,
            now=now,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        self._db.commit()
        return rotated_token

    def delete_account(self, user: User, payload: DeleteAccountRequest) -> None:
        if not verify_password(payload.current_password, user.password_hash):
            raise AuthError("Das aktuelle Passwort ist falsch.")
        self._db.delete(user)
        self._db.commit()

    def request_password_reset(
        self,
        payload: ForgotPasswordRequest,
        *,
        base_url: str | None = None,
    ) -> ForgotPasswordResponse:
        email = self._normalize_email(payload.email)
        user = self._db.execute(
            select(User).where(User.email == email, User.is_active.is_(True))
        ).scalar_one_or_none()

        smtp_ready = is_smtp_configured()
        is_local_env = settings.app_env.strip().lower() in {
            "local",
            "dev",
            "development",
        }
        generic_msg = (
            "Falls ein Konto mit dieser E-Mail-Adresse existiert, wurde ein Link "
            "zum Zurücksetzen des Passworts versendet."
        )

        if user is None:
            return ForgotPasswordResponse(
                message=generic_msg,
                delivery="smtp" if smtp_ready else "local_fallback",
            )

        now = datetime.now(timezone.utc)
        if smtp_ready:
            recent_token = self._db.execute(
                select(PasswordResetToken)
                .where(
                    PasswordResetToken.user_id == user.id,
                    PasswordResetToken.used_at.is_(None),
                    PasswordResetToken.created_at
                    > now - timedelta(seconds=RESET_REQUEST_COOLDOWN_SECONDS),
                )
                .limit(1)
            ).scalar_one_or_none()
            if recent_token is not None:
                return ForgotPasswordResponse(
                    message=generic_msg,
                    delivery="smtp",
                )

        self._db.execute(
            delete(PasswordResetToken).where(
                PasswordResetToken.user_id == user.id,
                PasswordResetToken.used_at.is_(None),
            )
        )

        raw_token = secrets.token_urlsafe(32)
        reset_row = PasswordResetToken(
            user_id=user.id,
            token_hash=hash_session_token(raw_token),
            expires_at=now + timedelta(minutes=PASSWORD_RESET_TTL_MINUTES),
            used_at=None,
            created_at=now,
        )
        self._db.add(reset_row)
        self._db.commit()

        configured_base = settings.public_base_url.rstrip("/")
        if configured_base and configured_base != "http://127.0.0.1:8000":
            effective_base = configured_base
        else:
            effective_base = (base_url or configured_base or "http://127.0.0.1:8000").rstrip("/")
        reset_url = f"{effective_base}/dashboard?reset_token={raw_token}"

        try:
            sent = send_password_reset_email(
                to_email=user.email,
                full_name=user.full_name,
                reset_url=reset_url,
                expires_minutes=PASSWORD_RESET_TTL_MINUTES,
            )
        except Exception as exc:
            logger.exception("SMTP-Fehler beim Passwort-Reset für %s", user.email)
            raise AuthError(
                "E-Mail zum Zurücksetzen konnte nicht gesendet werden. "
                "Bitte SMTP-Konfiguration prüfen."
            ) from exc

        if sent:
            return ForgotPasswordResponse(
                message=generic_msg,
                delivery="smtp",
            )

        if is_local_env:
            return ForgotPasswordResponse(
                message=(
                    "Kein SMTP-Server konfiguriert (Lokaler Modus): "
                    "Du kannst dein Passwort direkt über den generierten Reset-Link zurücksetzen."
                ),
                delivery="local_fallback",
                dev_reset_token=raw_token,
                dev_reset_url=reset_url,
            )

        return ForgotPasswordResponse(
            message=generic_msg,
            delivery="log_only",
        )

    def reset_password(self, payload: ResetPasswordRequest) -> None:
        cleaned_token = payload.token.strip()
        token_hash = hash_session_token(cleaned_token)
        now = datetime.now(timezone.utc)

        stmt = (
            select(PasswordResetToken, User)
            .join(User, PasswordResetToken.user_id == User.id)
            .where(
                PasswordResetToken.token_hash == token_hash,
                PasswordResetToken.used_at.is_(None),
                PasswordResetToken.expires_at > now,
                User.is_active.is_(True),
            )
        )
        row = self._db.execute(stmt).first()
        if row is None:
            raise AuthError(
                "Der Link oder Code zum Zurücksetzen ist ungültig oder abgelaufen."
            )

        reset_row, user = row
        self._validate_password(payload.new_password, email=user.email)

        user.password_hash = hash_password(payload.new_password)
        user.password_changed_at = now
        user.failed_login_attempts = 0
        user.locked_until = None
        user.updated_at = now
        reset_row.used_at = now

        self._db.execute(
            delete(PasswordResetToken).where(
                PasswordResetToken.user_id == user.id,
                PasswordResetToken.id != reset_row.id,
                PasswordResetToken.used_at.is_(None),
            )
        )
        self._db.execute(
            delete(UserSession).where(UserSession.user_id == user.id)
        )
        self._db.commit()

    def list_integrations(self, user: User) -> list[IntegrationRead]:
        return self._integrations.list_integrations(user)

    def upsert_integration(
        self,
        user: User,
        provider: str,
        payload: IntegrationUpdate,
    ) -> IntegrationRead:
        return self._integrations.upsert_integration(user, provider, payload)

    def disconnect_integration(self, user: User, provider: str) -> None:
        self._integrations.disconnect_integration(user, provider)
