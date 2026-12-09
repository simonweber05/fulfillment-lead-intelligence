"""create domain registry baseline

Revision ID: 0001_domain_registry
Revises:
Create Date: 2026-12-09
"""
from pathlib import Path

from alembic import op

revision = "0001_domain_registry"
down_revision = None
branch_labels = None
depends_on = None

SQL_FILE = Path(__file__).resolve().parents[1] / "sql" / "0001_create_domain_registry.sql"


def upgrade() -> None:
    sql = SQL_FILE.read_text(encoding="utf-8")
    op.execute(sql)


def downgrade() -> None:
    op.execute("DROP SCHEMA IF EXISTS registry CASCADE;")
