"""add score delta and tier promotion tracking to intelligence.lead_scores

Revision ID: 0008_score_delta_tracking
Revises: 0007_crm_sync_records
Create Date: 2026-12-09
"""
from alembic import op

revision = "0008_score_delta_tracking"
down_revision = "0007_crm_sync_records"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE intelligence.lead_scores
            ADD COLUMN previous_score      numeric(5, 2),
            ADD COLUMN score_delta         numeric(6, 2),
            ADD COLUMN previous_tier       intelligence.lead_tier,
            ADD COLUMN promoted_to_tier_a  boolean NOT NULL DEFAULT false;

        CREATE INDEX idx_lead_scores_scored_at
            ON intelligence.lead_scores (scored_at ASC);

        CREATE INDEX idx_lead_scores_promoted_tier_a
            ON intelligence.lead_scores (promoted_to_tier_a, scored_at DESC)
            WHERE promoted_to_tier_a = true;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP INDEX IF EXISTS intelligence.idx_lead_scores_promoted_tier_a;
        DROP INDEX IF EXISTS intelligence.idx_lead_scores_scored_at;

        ALTER TABLE intelligence.lead_scores
            DROP COLUMN IF EXISTS promoted_to_tier_a,
            DROP COLUMN IF EXISTS previous_tier,
            DROP COLUMN IF EXISTS score_delta,
            DROP COLUMN IF EXISTS previous_score;
        """
    )
