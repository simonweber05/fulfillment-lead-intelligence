"""add agency API keys, outbound webhooks, and Stripe RLS lookup

Revision ID: 0018_saas_agency_and_billing
Revises: 0017_saas_three_tier_rls
Create Date: 2026-12-21
"""
from pathlib import Path

from alembic import op

revision = "0018_saas_agency_and_billing"
down_revision = "0017_saas_three_tier_rls"
branch_labels = None
depends_on = None

SQL_FILE = (
    Path(__file__).resolve().parents[1]
    / "sql"
    / "0018_create_saas_agency_and_billing.sql"
)


def upgrade() -> None:
    sql = SQL_FILE.read_text(encoding="utf-8")
    op.execute(sql)


def downgrade() -> None:
    op.execute(
        """
        DROP FUNCTION IF EXISTS public.billing_resolve_tenant_by_stripe_customer(varchar);
        DROP FUNCTION IF EXISTS public.auth_resolve_tenant_by_api_key_hash(varchar);
        DROP TABLE IF EXISTS public.tenant_webhook_endpoints CASCADE;
        DROP TABLE IF EXISTS public.tenant_api_keys CASCADE;
        """
    )
