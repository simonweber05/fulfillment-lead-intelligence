"""create intelligence lead_scores table

Revision ID: 0005_lead_scores
Revises: 0004_extraction_signals
Create Date: 2026-12-09
"""
from alembic import op

revision = "0005_lead_scores"
down_revision = "0004_extraction_signals"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TYPE intelligence.lead_tier AS ENUM (
            'A',
            'B',
            'C',
            'D',
            'disqualified'
        );

        CREATE TABLE intelligence.lead_scores (
            id                          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            public_id                   uuid NOT NULL DEFAULT gen_random_uuid(),
            domain_id                   bigint NOT NULL
                                            REFERENCES registry.domains(id) ON DELETE CASCADE,
            web_entity_id               bigint NOT NULL
                                            REFERENCES registry.web_entities(id) ON DELETE CASCADE,
            entity_profile_id           bigint NOT NULL
                                            REFERENCES intelligence.entity_profiles(id) ON DELETE CASCADE,
            scoring_version             varchar(32) NOT NULL DEFAULT 'icp_v1',
            total_score                 numeric(5, 2) NOT NULL DEFAULT 0.00,
            tier                        intelligence.lead_tier NOT NULL,
            is_qualified_lead           boolean NOT NULL DEFAULT false,
            disqualification_reasons    jsonb NOT NULL DEFAULT '[]'::jsonb,
            dimension_scores            jsonb NOT NULL DEFAULT '{}'::jsonb,
            score_reasons               jsonb NOT NULL DEFAULT '[]'::jsonb,
            scored_at                   timestamptz NOT NULL DEFAULT now(),
            created_at                  timestamptz NOT NULL DEFAULT now(),
            updated_at                  timestamptz NOT NULL DEFAULT now(),

            CONSTRAINT uq_lead_scores_public_id UNIQUE (public_id),
            CONSTRAINT uq_lead_scores_web_entity UNIQUE (web_entity_id),
            CONSTRAINT chk_lead_scores_total_range
                CHECK (total_score >= 0 AND total_score <= 100)
        );

        CREATE INDEX idx_lead_scores_domain
            ON intelligence.lead_scores (domain_id);

        CREATE INDEX idx_lead_scores_tier_score
            ON intelligence.lead_scores (tier, total_score DESC);

        CREATE INDEX idx_lead_scores_qualified_score
            ON intelligence.lead_scores (is_qualified_lead, total_score DESC);

        CREATE TRIGGER trg_lead_scores_updated_at
        BEFORE UPDATE ON intelligence.lead_scores
        FOR EACH ROW EXECUTE FUNCTION registry.set_updated_at();
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS intelligence.lead_scores;
        DROP TYPE IF EXISTS intelligence.lead_tier;
        """
    )
