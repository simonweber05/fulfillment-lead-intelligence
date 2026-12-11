from datetime import datetime, timedelta, timezone
import secrets

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.auth.integration_service import IntegrationService
from app.auth.security import (
    SESSION_TTL_DAYS,
    hash_password,
    hash_session_token,
    verify_password,
)
from app.db.models.auth_models import User, UserSession
from app.dtos.auth import LoginRequest, ProfileUpdateRequest, RegisterRequest, UserRead
from app.dtos.integrations import IntegrationRead, IntegrationUpdate


class AuthError(ValueError):
    pass


class AuthConflictError(ValueError):
    pass


class AuthService:
    def __init__(self, db: Session) -> None:
        self._db = db
        self._integrations = IntegrationService(db)

    @staticmethod
    def _normalize_email(raw_email: str) -> str:
        cleaned = raw_email.strip().lower()
        if "@" not in cleaned or "." not in cleaned.split("@", 1)[-1]:
            raise AuthError("Bitte eine gültige E-Mail-Adresse eingeben.")
        return cleaned

    def register(self, payload: RegisterRequest) -> tuple[UserRead, str]:
        email = self._normalize_email(payload.email)
        existing = self._db.execute(
            select(User).where(User.email == email)
        ).scalar_one_or_none()
        if existing is not None:
            raise AuthConflictError("Für diese E-Mail-Adresse existiert bereits ein Konto.")

        now = datetime.now(timezone.utc)
        user = User(
            email=email,
            full_name=payload.full_name.strip(),
            company_name=(payload.company_name or "").strip() or None,
            password_hash=hash_password(payload.password),
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        self._db.add(user)
        self._db.flush()

        raw_token = self._create_session(user.id, now=now)
        self._db.commit()
        self._db.refresh(user)
        return UserRead.model_validate(user), raw_token

    def login(self, payload: LoginRequest) -> tuple[UserRead, str]:
        email = self._normalize_email(payload.email)
        user = self._db.execute(
            select(User).where(User.email == email, User.is_active.is_(True))
        ).scalar_one_or_none()
        if user is None or not verify_password(payload.password, user.password_hash):
            raise AuthError("E-Mail oder Passwort ist falsch.")

        raw_token = self._create_session(user.id, now=datetime.now(timezone.utc))
        self._db.commit()
        return UserRead.model_validate(user), raw_token

    def _create_session(self, user_id: int, *, now: datetime) -> str:
        raw_token = secrets.token_urlsafe(32)
        sess = UserSession(
            user_id=user_id,
            token_hash=hash_session_token(raw_token),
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
            select(User)
            .join(UserSession, UserSession.user_id == User.id)
            .where(
                UserSession.token_hash == token_hash,
                UserSession.expires_at > now,
                User.is_active.is_(True),
            )
        )
        return self._db.execute(stmt).scalar_one_or_none()

    def update_profile(self, user: User, payload: ProfileUpdateRequest) -> UserRead:
        if payload.full_name is not None:
            user.full_name = payload.full_name.strip()
        if payload.company_name is not None:
            user.company_name = payload.company_name.strip() or None
        user.updated_at = datetime.now(timezone.utc)
        self._db.commit()
        self._db.refresh(user)
        return UserRead.model_validate(user)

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
