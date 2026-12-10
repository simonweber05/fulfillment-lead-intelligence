"""add multidimensional fit, intent, confidence scoring fields to intelligence.lead_scores

Revision ID: 0010_multidimensional_scoring
Revises: 0009_icp_profiles_signals
Create Date: 2026-12-10
"""
from alembic import op

revision = "0010_multidimensional_scoring"
down_revision = "0009_icp_profiles_signals"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE intelligence.lead_scores
            ADD COLUMN icp_profile_key      varchar(64),
            ADD COLUMN fit_score            numeric(5, 2) NOT NULL DEFAULT 0.00,
            ADD COLUMN intent_score         numeric(5, 2) NOT NULL DEFAULT 0.00,
            ADD COLUMN confidence_score     numeric(5, 2) NOT NULL DEFAULT 0.00,
            ADD COLUMN lead_type            varchar(32) NOT NULL DEFAULT 'unknown',
            ADD COLUMN sales_recommendation text;

        CREATE INDEX idx_lead_scores_fit_intent
            ON intelligence.lead_scores (fit_score DESC, intent_score DESC);

        CREATE INDEX idx_lead_scores_lead_type
            ON intelligence.lead_scores (lead_type);
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP INDEX IF EXISTS intelligence.idx_lead_scores_lead_type;
        DROP INDEX IF EXISTS intelligence.idx_lead_scores_fit_intent;

        ALTER TABLE intelligence.lead_scores
            DROP COLUMN IF EXISTS sales_recommendation,
            DROP COLUMN IF EXISTS lead_type,
            DROP COLUMN IF EXISTS confidence_score,
            DROP COLUMN IF EXISTS intent_score,
            DROP COLUMN IF EXISTS fit_score,
            DROP COLUMN IF EXISTS icp_profile_key;
        """
    )
