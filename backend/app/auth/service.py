from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import secrets
import uuid

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.db.models.intelligence_models import AppIntegration, User, UserSession

SESSION_COOKIE_NAME = "fli_session"
SESSION_TTL_DAYS = 14
PBKDF2_ITERATIONS = 260_000


class AuthError(ValueError):
    pass


class AuthConflictError(ValueError):
    pass


class UserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    public_id: uuid.UUID
    email: str
    full_name: str
    company_name: str | None = None
    created_at: datetime


class RegisterRequest(BaseModel):
    email: str = Field(min_length=5, max_length=255)
    full_name: str = Field(min_length=2, max_length=160)
    company_name: str | None = Field(default=None, max_length=200)
    password: str = Field(min_length=8, max_length=128)


class LoginRequest(BaseModel):
    email: str = Field(min_length=5, max_length=255)
    password: str = Field(min_length=1, max_length=128)


class ProfileUpdateRequest(BaseModel):
    full_name: str | None = Field(default=None, min_length=2, max_length=160)
    company_name: str | None = Field(default=None, max_length=200)


class IntegrationCatalogItem(BaseModel):
    provider: str
    display_name: str
    category: str
    description: str
    credential_label: str
    credential_placeholder: str
    requires_login: bool = False
    login_label: str | None = None
    login_placeholder: str | None = None
    supports_live_sync: bool = False


class IntegrationRead(BaseModel):
    provider: str
    display_name: str
    category: str
    description: str
    credential_label: str
    credential_placeholder: str
    requires_login: bool = False
    login_label: str | None = None
    login_placeholder: str | None = None
    supports_live_sync: bool = False
    is_connected: bool = False
    login: str | None = None
    masked_token: str | None = None
    settings: dict[str, object] = Field(default_factory=dict)
    last_tested_at: datetime | None = None
    last_error: str | None = None
    updated_at: datetime | None = None


class IntegrationUpdate(BaseModel):
    login: str | None = Field(default=None, max_length=255)
    access_token: str = Field(min_length=4, max_length=2048)
    settings: dict[str, object] = Field(default_factory=dict)


INTEGRATION_CATALOG: tuple[IntegrationCatalogItem, ...] = (
    IntegrationCatalogItem(
        provider="dataforseo",
        display_name="DataForSEO (Shop-Suche)",
        category="Discovery",
        description="Findet echte E-Commerce-Shops über Google-Suchergebnisse – direkt ohne .env konfigurierbar.",
        requires_login=True,
        login_label="DataForSEO Login (E-Mail)",
        login_placeholder="user@firma.de",
        credential_label="DataForSEO API-Passwort",
        credential_placeholder="API-Passwort aus DataForSEO Dashboard",
        supports_live_sync=True,
    ),
    IntegrationCatalogItem(
        provider="hubspot",
        display_name="HubSpot CRM",
        category="CRM",
        description="Synchronisiert qualifizierte Leads inkl. Bestellungen/Monat, SKUs und Umsatzpotenzial direkt als Companies.",
        credential_label="Private App Access Token",
        credential_placeholder="pat-eu1-...",
        supports_live_sync=True,
    ),
    IntegrationCatalogItem(
        provider="pipedrive",
        display_name="Pipedrive",
        category="CRM",
        description="API-Token hinterlegen, um Leads als Organisationen & Deals zu übertragen.",
        credential_label="API Token",
        credential_placeholder="Pipedrive API Token",
        supports_live_sync=False,
    ),
    IntegrationCatalogItem(
        provider="slack",
        display_name="Slack Benachrichtigungen",
        category="Benachrichtigung",
        description="Incoming Webhook URL für Benachrichtigungen bei neuen Tier-A-Leads.",
        credential_label="Webhook URL",
        credential_placeholder="https://hooks.slack.com/services/...",
        supports_live_sync=False,
    ),
    IntegrationCatalogItem(
        provider="webhook",
        display_name="Custom Webhook (Make / Zapier / n8n)",
        category="Automation",
        description="Ziel-URL für automatisierte Übergabe an eigene Workflows.",
        credential_label="Webhook URL / Secret",
        credential_placeholder="https://hook.eu2.make.com/...",
        supports_live_sync=False,
    ),
)

CATALOG_BY_PROVIDER: dict[str, IntegrationCatalogItem] = {
    item.provider: item for item in INTEGRATION_CATALOG
}


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        PBKDF2_ITERATIONS,
    )
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        algo, raw_iters, salt, expected_hex = stored_hash.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            salt.encode("utf-8"),
            int(raw_iters),
        )
        return hmac.compare_digest(dk.hex(), expected_hex)
    except Exception:
        return False


def _hash_session_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _mask_secret(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = raw.strip()
    if len(cleaned) <= 8:
        return "••••"
    return f"{cleaned[:6]}••••{cleaned[-4:]}"


def get_active_hubspot_token_from_db(db: Session) -> str | None:
    row = db.execute(
        select(AppIntegration)
        .where(
            AppIntegration.provider == "hubspot",
            AppIntegration.is_connected.is_(True),
        )
        .order_by(AppIntegration.updated_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    if row is None:
        return None
    token = (row.credentials or {}).get("access_token")
    return str(token).strip() if token else None


def get_active_dataforseo_credentials_from_db(db: Session) -> tuple[str | None, str | None]:
    row = db.execute(
        select(AppIntegration)
        .where(
            AppIntegration.provider == "dataforseo",
            AppIntegration.is_connected.is_(True),
        )
        .order_by(AppIntegration.updated_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    if row is None:
        return None, None
    creds = row.credentials or {}
    login = str(creds.get("login", "")).strip() or None
    password = str(creds.get("access_token", "")).strip() or None
    return login, password


class AuthService:
    def __init__(self, db: Session) -> None:
        self._db = db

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
            token_hash=_hash_session_token(raw_token),
            expires_at=now + timedelta(days=SESSION_TTL_DAYS),
            created_at=now,
        )
        self._db.add(sess)
        self._db.flush()
        return raw_token

    def logout(self, raw_token: str | None) -> None:
        if not raw_token:
            return
        token_hash = _hash_session_token(raw_token)
        self._db.execute(
            delete(UserSession).where(UserSession.token_hash == token_hash)
        )
        self._db.commit()

    def get_user_by_session_token(self, raw_token: str | None) -> User | None:
        if not raw_token:
            return None
        token_hash = _hash_session_token(raw_token)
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
        rows = list(
            self._db.execute(
                select(AppIntegration).where(AppIntegration.user_id == user.id)
            )
            .scalars()
            .all()
        )
        by_provider = {r.provider: r for r in rows}
        result: list[IntegrationRead] = []
        for item in INTEGRATION_CATALOG:
            row = by_provider.get(item.provider)
            creds = (row.credentials or {}) if row else {}
            token = creds.get("access_token")
            login_val = creds.get("login")
            result.append(
                IntegrationRead(
                    provider=item.provider,
                    display_name=item.display_name,
                    category=item.category,
                    description=item.description,
                    credential_label=item.credential_label,
                    credential_placeholder=item.credential_placeholder,
                    requires_login=item.requires_login,
                    login_label=item.login_label,
                    login_placeholder=item.login_placeholder,
                    supports_live_sync=item.supports_live_sync,
                    is_connected=bool(row.is_connected) if row else False,
                    login=str(login_val) if login_val else None,
                    masked_token=_mask_secret(str(token)) if token else None,
                    settings=dict(row.settings or {}) if row else {},
                    last_tested_at=row.last_tested_at if row else None,
                    last_error=row.last_error if row else None,
                    updated_at=row.updated_at if row else None,
                )
            )
        return result

    def upsert_integration(
        self,
        user: User,
        provider: str,
        payload: IntegrationUpdate,
    ) -> IntegrationRead:
        key = provider.strip().lower()
        catalog_item = CATALOG_BY_PROVIDER.get(key)
        if catalog_item is None:
            raise LookupError(f"Unbekannte Integration '{provider}'.")

        now = datetime.now(timezone.utc)
        row = self._db.execute(
            select(AppIntegration).where(
                AppIntegration.user_id == user.id,
                AppIntegration.provider == key,
            )
        ).scalar_one_or_none()

        token_val = payload.access_token.strip()
        login_val = (payload.login or "").strip() or None
        creds_dict: dict[str, object] = {"access_token": token_val}
        if login_val is not None:
            creds_dict["login"] = login_val

        if row is None:
            row = AppIntegration(
                user_id=user.id,
                provider=key,
                display_name=catalog_item.display_name,
                is_connected=True,
                credentials=creds_dict,
                settings=dict(payload.settings or {}),
                last_tested_at=None,
                last_error=None,
                created_at=now,
                updated_at=now,
            )
            self._db.add(row)
        else:
            row.is_connected = True
            row.credentials = creds_dict
            row.settings = dict(payload.settings or {})
            row.last_error = None
            row.updated_at = now

        self._db.commit()
        self._db.refresh(row)
        return IntegrationRead(
            provider=catalog_item.provider,
            display_name=catalog_item.display_name,
            category=catalog_item.category,
            description=catalog_item.description,
            credential_label=catalog_item.credential_label,
            credential_placeholder=catalog_item.credential_placeholder,
            requires_login=catalog_item.requires_login,
            login_label=catalog_item.login_label,
            login_placeholder=catalog_item.login_placeholder,
            supports_live_sync=catalog_item.supports_live_sync,
            is_connected=True,
            login=login_val,
            masked_token=_mask_secret(token_val),
            settings=dict(row.settings or {}),
            last_tested_at=row.last_tested_at,
            last_error=row.last_error,
            updated_at=row.updated_at,
        )

    def disconnect_integration(self, user: User, provider: str) -> None:
        key = provider.strip().lower()
        if key not in CATALOG_BY_PROVIDER:
            raise LookupError(f"Unbekannte Integration '{provider}'.")
        self._db.execute(
            delete(AppIntegration).where(
                AppIntegration.user_id == user.id,
                AppIntegration.provider == key,
            )
        )
        self._db.commit()
