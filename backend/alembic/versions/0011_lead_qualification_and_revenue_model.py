"""add lead qualification, manual overrides, and revenue potential pricing model

Revision ID: 0011_qualification_revenue
Revises: 0010_multidimensional_scoring
Create Date: 2026-12-10
"""
from alembic import op

revision = "0011_qualification_revenue"
down_revision = "0010_multidimensional_scoring"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE intelligence.entity_profiles
            ADD COLUMN manual_overrides        jsonb NOT NULL DEFAULT '{}'::jsonb,
            ADD COLUMN sales_status            varchar(32) NOT NULL DEFAULT 'new',
            ADD COLUMN next_action             text,
            ADD COLUMN internal_notes          text,
            ADD COLUMN sales_status_updated_at timestamptz;

        CREATE INDEX idx_entity_profiles_sales_status
            ON intelligence.entity_profiles (sales_status);

        ALTER TABLE intelligence.lead_scores
            ADD COLUMN estimated_monthly_parcels     integer,
            ADD COLUMN estimated_monthly_revenue_eur numeric(10, 2),
            ADD COLUMN revenue_potential_score       numeric(5, 2) NOT NULL DEFAULT 0.00,
            ADD COLUMN revenue_calculation_breakdown jsonb NOT NULL DEFAULT '{}'::jsonb;

        CREATE INDEX idx_lead_scores_monthly_revenue
            ON intelligence.lead_scores (estimated_monthly_revenue_eur DESC NULLS LAST);

        CREATE TABLE intelligence.pricing_configs (
            id                          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            public_id                   uuid NOT NULL DEFAULT gen_random_uuid(),
            config_key                  varchar(64) NOT NULL,
            display_name                text NOT NULL,
            is_active                   boolean NOT NULL DEFAULT false,
            working_days_per_month      integer NOT NULL DEFAULT 22,
            pick_pack_fee_eur           numeric(8, 2) NOT NULL DEFAULT 2.50,
            monthly_storage_fee_eur     numeric(10, 2) NOT NULL DEFAULT 30.00,
            monthly_base_fee_eur        numeric(10, 2) NOT NULL DEFAULT 0.00,
            target_monthly_revenue_eur  numeric(10, 2) NOT NULL DEFAULT 2500.00,
            created_at                  timestamptz NOT NULL DEFAULT now(),
            updated_at                  timestamptz NOT NULL DEFAULT now(),

            CONSTRAINT uq_pricing_configs_public_id UNIQUE (public_id),
            CONSTRAINT uq_pricing_configs_key UNIQUE (config_key),
            CONSTRAINT chk_pricing_working_days CHECK (working_days_per_month >= 1 AND working_days_per_month <= 31),
            CONSTRAINT chk_pricing_fees_non_negative CHECK (
                pick_pack_fee_eur >= 0
                AND monthly_storage_fee_eur >= 0
                AND monthly_base_fee_eur >= 0
                AND target_monthly_revenue_eur > 0
            )
        );

        CREATE UNIQUE INDEX uq_pricing_configs_single_active
            ON intelligence.pricing_configs (is_active)
            WHERE is_active = true;

        CREATE TRIGGER trg_pricing_configs_updated_at
        BEFORE UPDATE ON intelligence.pricing_configs
        FOR EACH ROW EXECUTE FUNCTION registry.set_updated_at();

        INSERT INTO intelligence.pricing_configs (
            config_key,
            display_name,
            is_active,
            working_days_per_month,
            pick_pack_fee_eur,
            monthly_storage_fee_eur,
            monthly_base_fee_eur,
            target_monthly_revenue_eur
        )
        VALUES (
            'weber_simon_standard_v1',
            'Weber-Simon Standard-Preismodell',
            true,
            22,
            2.50,
            30.00,
            0.00,
            2500.00
        )
        ON CONFLICT (config_key) DO NOTHING;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP INDEX IF EXISTS intelligence.uq_pricing_configs_single_active;
        DROP TABLE IF EXISTS intelligence.pricing_configs;

        DROP INDEX IF EXISTS intelligence.idx_lead_scores_monthly_revenue;
        ALTER TABLE intelligence.lead_scores
            DROP COLUMN IF EXISTS revenue_calculation_breakdown,
            DROP COLUMN IF EXISTS revenue_potential_score,
            DROP COLUMN IF EXISTS estimated_monthly_revenue_eur,
            DROP COLUMN IF EXISTS estimated_monthly_parcels;

        DROP INDEX IF EXISTS intelligence.idx_entity_profiles_sales_status;
        ALTER TABLE intelligence.entity_profiles
            DROP COLUMN IF EXISTS sales_status_updated_at,
            DROP COLUMN IF EXISTS internal_notes,
            DROP COLUMN IF EXISTS next_action,
            DROP COLUMN IF EXISTS sales_status,
            DROP COLUMN IF EXISTS manual_overrides;
        """
    )
