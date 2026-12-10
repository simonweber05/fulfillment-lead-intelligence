"""add explicit sku count and monthly order range fields to entity_profiles

Revision ID: 0012_sku_and_monthly_orders
Revises: 0011_qualification_revenue
Create Date: 2026-12-10
"""
from alembic import op

revision = "0012_sku_and_monthly_orders"
down_revision = "0011_qualification_revenue"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE intelligence.entity_profiles
            ADD COLUMN estimated_sku_count           integer,
            ADD COLUMN sku_count_evidence_type       varchar(16) NOT NULL DEFAULT 'unknown',
            ADD COLUMN estimated_monthly_orders      integer,
            ADD COLUMN monthly_order_range           varchar(32) NOT NULL DEFAULT 'unknown',
            ADD COLUMN monthly_order_evidence_type   varchar(16) NOT NULL DEFAULT 'unknown';

        CREATE INDEX idx_entity_profiles_monthly_order_range
            ON intelligence.entity_profiles (monthly_order_range);

        CREATE INDEX idx_entity_profiles_sku_count
            ON intelligence.entity_profiles (estimated_sku_count);
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP INDEX IF EXISTS intelligence.idx_entity_profiles_sku_count;
        DROP INDEX IF EXISTS intelligence.idx_entity_profiles_monthly_order_range;

        ALTER TABLE intelligence.entity_profiles
            DROP COLUMN IF EXISTS monthly_order_evidence_type,
            DROP COLUMN IF EXISTS monthly_order_range,
            DROP COLUMN IF EXISTS estimated_monthly_orders,
            DROP COLUMN IF EXISTS sku_count_evidence_type,
            DROP COLUMN IF EXISTS estimated_sku_count;
        """
    )
