from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
import uuid

from sqlalchemy import event, text
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from app.db.session import SessionLocal

RLS_RUNTIME_ROLE = "fli_rls_user"
TENANT_GUC_NAME = "app.current_tenant_id"

_INFO_ENFORCE_RLS = "rls_enforce"
_INFO_TENANT_ID = "rls_tenant_id"


@dataclass(frozen=True)
class ResolvedEmailAuthTarget:
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    is_active: bool


@dataclass(frozen=True)
class ResolvedSessionAuthTarget:
    session_id: uuid.UUID
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    expires_at: datetime


@dataclass(frozen=True)
class ResolvedResetTokenTarget:
    reset_id: uuid.UUID
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    expires_at: datetime
    used_at: datetime | None


@dataclass(frozen=True)
class ResolvedApiKeyTarget:
    api_key_id: uuid.UUID
    tenant_id: uuid.UUID
    created_by_user_id: uuid.UUID | None
    revoked_at: datetime | None


@dataclass(frozen=True)
class AdminTenantSummaryRow:
    tenant_id: uuid.UUID
    tenant_name: str
    plan_tier: str
    credit_balance: int
    daily_live_search_limit: int
    is_system_admin: bool
    owner_email: str | None
    users_count: int
    unlocked_shops_count: int
    created_at: datetime


def _apply_rls_to_connection(
    conn: Connection,
    *,
    tenant_id: uuid.UUID | None,
    enforce_role: bool = True,
) -> None:
    if enforce_role:
        conn.execute(text(f"SET LOCAL ROLE {RLS_RUNTIME_ROLE}"))
    tenant_str = str(tenant_id) if tenant_id is not None else ""
    conn.execute(
        text("SELECT set_config(:guc_name, :tenant_val, true)"),
        {"guc_name": TENANT_GUC_NAME, "tenant_val": tenant_str},
    )


@event.listens_for(SessionLocal, "after_begin")
def _reapply_rls_on_transaction_begin(
    session: Session,
    _transaction: object,
    connection: Connection,
) -> None:
    """
    Stellt sicher, dass nach jedem COMMIT/REFRESH automatisch in der Folge-Transaktion
    wieder SET LOCAL ROLE fli_rls_user und SET LOCAL app.current_tenant_id aktiv sind.
    """
    if not session.info.get(_INFO_ENFORCE_RLS):
        return
    tenant_id: uuid.UUID | None = session.info.get(_INFO_TENANT_ID)
    _apply_rls_to_connection(connection, tenant_id=tenant_id, enforce_role=True)


def bind_session_rls_context(
    db: Session,
    tenant_id: uuid.UUID | None,
    *,
    enforce_role: bool = True,
) -> None:
    """
    Bindet eine bestehende SQLAlchemy-Session transaktions- und Pool-sicher an einen
    Mandanten (oder bei tenant_id=None in den Fail-Closed-Zustand ohne aktiven Tenant).
    """
    db.info[_INFO_ENFORCE_RLS] = enforce_role
    db.info[_INFO_TENANT_ID] = tenant_id
    conn = db.connection()
    _apply_rls_to_connection(conn, tenant_id=tenant_id, enforce_role=enforce_role)


def clear_session_rls_context(db: Session) -> None:
    was_enforced = bool(db.info.pop(_INFO_ENFORCE_RLS, None))
    db.info.pop(_INFO_TENANT_ID, None)
    if was_enforced and db.in_transaction():
        try:
            conn = db.connection()
            conn.execute(text("RESET ROLE"))
            conn.execute(
                text("SELECT set_config(:guc_name, '', true)"),
                {"guc_name": TENANT_GUC_NAME},
            )
        except Exception:
            db.rollback()


@contextmanager
def rls_session(
    tenant_id: uuid.UUID | None = None,
) -> Generator[Session, None, None]:
    """
    Öffnet eine RLS-erzwungene DB-Session (unter Rolle fli_rls_user).
    Ohne tenant_id greift Fail-Closed (0 Zeilen auf allen Ebene-2/3-Tabellen).
    """
    db = SessionLocal()
    try:
        bind_session_rls_context(db, tenant_id=tenant_id, enforce_role=True)
        yield db
    finally:
        clear_session_rls_context(db)
        db.close()


def resolve_auth_target_by_email(
    db: Session,
    email: str,
) -> ResolvedEmailAuthTarget | None:
    row = db.execute(
        text(
            "SELECT user_id, tenant_id, is_active "
            "FROM public.auth_resolve_tenant_by_email(:email)"
        ),
        {"email": email.strip().lower()},
    ).first()
    if row is None:
        return None
    return ResolvedEmailAuthTarget(
        user_id=row.user_id,
        tenant_id=row.tenant_id,
        is_active=bool(row.is_active),
    )


def resolve_auth_target_by_session_hash(
    db: Session,
    token_hash: str,
) -> ResolvedSessionAuthTarget | None:
    row = db.execute(
        text(
            "SELECT session_id, user_id, tenant_id, expires_at "
            "FROM public.auth_resolve_tenant_by_session_hash(:token_hash)"
        ),
        {"token_hash": token_hash},
    ).first()
    if row is None:
        return None
    return ResolvedSessionAuthTarget(
        session_id=row.session_id,
        user_id=row.user_id,
        tenant_id=row.tenant_id,
        expires_at=row.expires_at,
    )


def resolve_auth_target_by_reset_hash(
    db: Session,
    token_hash: str,
) -> ResolvedResetTokenTarget | None:
    row = db.execute(
        text(
            "SELECT reset_id, user_id, tenant_id, expires_at, used_at "
            "FROM public.auth_resolve_tenant_by_reset_hash(:token_hash)"
        ),
        {"token_hash": token_hash},
    ).first()
    if row is None:
        return None
    return ResolvedResetTokenTarget(
        reset_id=row.reset_id,
        user_id=row.user_id,
        tenant_id=row.tenant_id,
        expires_at=row.expires_at,
        used_at=row.used_at,
    )


def resolve_auth_target_by_api_key_hash(
    db: Session,
    key_hash: str,
) -> ResolvedApiKeyTarget | None:
    row = db.execute(
        text(
            "SELECT api_key_id, tenant_id, created_by_user_id, revoked_at "
            "FROM public.auth_resolve_tenant_by_api_key_hash(:key_hash)"
        ),
        {"key_hash": key_hash},
    ).first()
    if row is None:
        return None
    return ResolvedApiKeyTarget(
        api_key_id=row.api_key_id,
        tenant_id=row.tenant_id,
        created_by_user_id=row.created_by_user_id,
        revoked_at=row.revoked_at,
    )


def resolve_tenant_id_by_stripe_customer(
    db: Session,
    stripe_customer_id: str,
) -> uuid.UUID | None:
    row = db.execute(
        text(
            "SELECT tenant_id "
            "FROM public.billing_resolve_tenant_by_stripe_customer(:cust_id)"
        ),
        {"cust_id": stripe_customer_id.strip()},
    ).first()
    if row is None:
        return None
    return row.tenant_id


def admin_list_tenants_directory(
    db: Session,
    *,
    acting_admin_tenant_id: uuid.UUID,
) -> list[AdminTenantSummaryRow]:
    bind_session_rls_context(db, acting_admin_tenant_id, enforce_role=True)
    try:
        rows = db.execute(
            text(
                "SELECT tenant_id, tenant_name, plan_tier, credit_balance, "
                "daily_live_search_limit, is_system_admin, owner_email, "
                "users_count, unlocked_shops_count, created_at "
                "FROM public.admin_list_tenants_summary()"
            )
        ).all()
        return [
            AdminTenantSummaryRow(
                tenant_id=r.tenant_id,
                tenant_name=r.tenant_name,
                plan_tier=r.plan_tier,
                credit_balance=int(r.credit_balance),
                daily_live_search_limit=int(r.daily_live_search_limit),
                is_system_admin=bool(r.is_system_admin),
                owner_email=r.owner_email,
                users_count=int(r.users_count or 0),
                unlocked_shops_count=int(r.unlocked_shops_count or 0),
                created_at=r.created_at,
            )
            for r in rows
        ]
    finally:
        clear_session_rls_context(db)
