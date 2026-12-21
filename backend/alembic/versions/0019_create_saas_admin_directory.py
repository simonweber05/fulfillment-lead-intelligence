"""add system admin tenant directory RLS function

Revision ID: 0019_saas_admin_directory
Revises: 0018_saas_agency_and_billing
Create Date: 2026-12-21
"""
from pathlib import Path

from alembic import op

revision = "0019_saas_admin_directory"
down_revision = "0018_saas_agency_and_billing"
branch_labels = None
depends_on = None

SQL_FILE = (
    Path(__file__).resolve().parents[1]
    / "sql"
    / "0019_create_saas_admin_directory.sql"
)


def upgrade() -> None:
    sql = SQL_FILE.read_text(encoding="utf-8")
    op.execute(sql)


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS public.admin_list_tenants_summary();")
