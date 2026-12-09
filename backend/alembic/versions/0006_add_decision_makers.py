"""add decision_makers jsonb column to intelligence.entity_profiles

Revision ID: 0006_decision_makers
Revises: 0005_lead_scores
Create Date: 2026-12-09
"""
from alembic import op

revision = "0006_decision_makers"
down_revision = "0005_lead_scores"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE intelligence.entity_profiles
            ADD COLUMN decision_makers jsonb NOT NULL DEFAULT '[]'::jsonb;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE intelligence.entity_profiles
            DROP COLUMN IF EXISTS decision_makers;
        """
    )
