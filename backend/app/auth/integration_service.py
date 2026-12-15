from datetime import datetime, timezone

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.auth.catalog import CATALOG_BY_PROVIDER, INTEGRATION_CATALOG
from app.auth.security import mask_secret
from app.db.models.auth_models import AppIntegration, User
from app.dtos.integrations import IntegrationRead, IntegrationUpdate


def get_active_hubspot_token_from_db(
    db: Session,
    *,
    user_id: int | None = None,
) -> str | None:
    stmt = select(AppIntegration).where(
        AppIntegration.provider == "hubspot",
        AppIntegration.is_connected.is_(True),
    )
    if user_id is not None:
        stmt = stmt.where(AppIntegration.user_id == user_id)
    row = db.execute(
        stmt.order_by(AppIntegration.updated_at.desc()).limit(1)
    ).scalar_one_or_none()
    if row is None:
        return None
    token = (row.credentials or {}).get("access_token")
    return str(token).strip() if token else None


def get_active_dataforseo_credentials_from_db(
    db: Session,
    *,
    user_id: int | None = None,
) -> tuple[str | None, str | None]:
    stmt = select(AppIntegration).where(
        AppIntegration.provider == "dataforseo",
        AppIntegration.is_connected.is_(True),
    )
    if user_id is not None:
        stmt = stmt.where(AppIntegration.user_id == user_id)
    row = db.execute(
        stmt.order_by(AppIntegration.updated_at.desc()).limit(1)
    ).scalar_one_or_none()
    if row is None:
        return None, None
    creds = row.credentials or {}
    login = str(creds.get("login", "")).strip() or None
    password = str(creds.get("access_token", "")).strip() or None
    return login, password


class IntegrationService:
    def __init__(self, db: Session) -> None:
        self._db = db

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
                    masked_token=mask_secret(str(token)) if token else None,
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
            masked_token=mask_secret(token_val),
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
