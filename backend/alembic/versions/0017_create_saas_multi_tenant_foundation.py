"""create 3-tier multi-tenant SaaS UUID schema and PostgreSQL RLS policies

Revision ID: 0017_saas_three_tier_rls
Revises: 0016_account_security_sessions
Create Date: 2026-12-15
"""
from pathlib import Path

from alembic import op

revision = "0017_saas_three_tier_rls"
down_revision = "0016_account_security_sessions"
branch_labels = None
depends_on = None

SQL_FILE = (
    Path(__file__).resolve().parents[1]
    / "sql"
    / "0017_create_saas_multi_tenant_foundation.sql"
)


def upgrade() -> None:
    sql = SQL_FILE.read_text(encoding="utf-8")
    op.execute(sql)


def downgrade() -> None:
    op.execute(
        """
        DROP VIEW IF EXISTS public.v_active_global_contacts;

        DROP TABLE IF EXISTS public.tenant_list_items CASCADE;
        DROP TABLE IF EXISTS public.tenant_lists CASCADE;
        DROP TABLE IF EXISTS public.tenant_shop_profiles CASCADE;
        DROP TABLE IF EXISTS public.tenant_live_search_logs CASCADE;
        DROP TABLE IF EXISTS public.credit_ledger CASCADE;
        DROP TABLE IF EXISTS public.tenant_password_reset_tokens CASCADE;
        DROP TABLE IF EXISTS public.tenant_user_sessions CASCADE;
        DROP TABLE IF EXISTS public.users CASCADE;
        DROP TABLE IF EXISTS public.tenants CASCADE;
        DROP TABLE IF EXISTS public.global_search_cache CASCADE;
        DROP TABLE IF EXISTS public.global_contacts CASCADE;
        DROP TABLE IF EXISTS public.global_shops CASCADE;

        DROP FUNCTION IF EXISTS public.auth_resolve_tenant_by_reset_hash(varchar);
        DROP FUNCTION IF EXISTS public.auth_resolve_tenant_by_session_hash(varchar);
        DROP FUNCTION IF EXISTS public.auth_resolve_tenant_by_email(citext);
        DROP FUNCTION IF EXISTS public.current_app_tenant_id();
        DROP FUNCTION IF EXISTS public.fn_sync_tenant_credit_balance();
        DROP FUNCTION IF EXISTS public.fn_prevent_credit_ledger_mutation();

        DROP TYPE IF EXISTS public.saas_user_role;
        DROP TYPE IF EXISTS public.saas_plan_tier;
        """
    )
