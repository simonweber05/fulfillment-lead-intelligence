"""add icp_profiles table and structured fulfillment signal fields

Revision ID: 0009_icp_profiles_signals
Revises: 0008_score_delta_tracking
Create Date: 2026-12-10
"""
from alembic import op

revision = "0009_icp_profiles_signals"
down_revision = "0008_score_delta_tracking"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TYPE crawler.page_category ADD VALUE IF NOT EXISTS 'returns';
        ALTER TYPE crawler.page_category ADD VALUE IF NOT EXISTS 'careers';

        ALTER TYPE intelligence.signal_category ADD VALUE IF NOT EXISTS 'marketplace';
        ALTER TYPE intelligence.signal_category ADD VALUE IF NOT EXISTS 'growth_signal';

        CREATE TABLE intelligence.icp_profiles (
            id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            public_id       uuid NOT NULL DEFAULT gen_random_uuid(),
            profile_key     varchar(64) NOT NULL,
            display_name    text NOT NULL,
            description     text,
            is_active       boolean NOT NULL DEFAULT false,
            config          jsonb NOT NULL DEFAULT '{}'::jsonb,
            created_at      timestamptz NOT NULL DEFAULT now(),
            updated_at      timestamptz NOT NULL DEFAULT now(),

            CONSTRAINT uq_icp_profiles_public_id UNIQUE (public_id),
            CONSTRAINT uq_icp_profiles_key UNIQUE (profile_key)
        );

        CREATE UNIQUE INDEX uq_icp_profiles_single_active
            ON intelligence.icp_profiles (is_active)
            WHERE is_active = true;

        CREATE TRIGGER trg_icp_profiles_updated_at
        BEFORE UPDATE ON intelligence.icp_profiles
        FOR EACH ROW EXECUTE FUNCTION registry.set_updated_at();

        ALTER TABLE intelligence.entity_profiles
            ADD COLUMN fulfillment_status                varchar(32) NOT NULL DEFAULT 'unknown',
            ADD COLUMN fulfillment_status_evidence_type  varchar(16) NOT NULL DEFAULT 'unknown',
            ADD COLUMN daily_parcel_volume               integer,
            ADD COLUMN parcel_volume_range               varchar(32) NOT NULL DEFAULT 'unknown',
            ADD COLUMN parcel_volume_evidence_type       varchar(16) NOT NULL DEFAULT 'unknown',
            ADD COLUMN warehouse_type                    varchar(32) NOT NULL DEFAULT 'unknown',
            ADD COLUMN return_process                    varchar(32) NOT NULL DEFAULT 'unknown',
            ADD COLUMN marketplaces                      jsonb NOT NULL DEFAULT '[]'::jsonb,
            ADD COLUMN growth_signals                    jsonb NOT NULL DEFAULT '[]'::jsonb;

        ALTER TABLE intelligence.extraction_evidences
            ADD COLUMN evidence_type                     varchar(16) NOT NULL DEFAULT 'verified';

        CREATE INDEX idx_entity_profiles_fulfillment_status
            ON intelligence.entity_profiles (fulfillment_status);

        CREATE INDEX idx_entity_profiles_parcel_volume_range
            ON intelligence.entity_profiles (parcel_volume_range);

        INSERT INTO intelligence.icp_profiles (
            profile_key,
            display_name,
            description,
            is_active,
            config
        )
        VALUES (
            'weber_simon_smb_v1',
            'Weber-Simon Fulfillment SMB v1',
            'Zielkundenprofil für kleine und mittlere E-Commerce-Shops (10–100 Pakete/Tag, Region Speyer / Rhein-Neckar, idealerweise Eigenabwicklung).',
            true,
            '{
                "target_segment": "Kleine und mittlere E-Commerce-Shops (inhabergeführt / kleine Teams)",
                "target_region_label": "Speyer, Rhein-Neckar und Umgebung",
                "regional_postal_prefixes": ["60", "61", "63", "64", "65", "67", "68", "69", "76"],
                "core_wms_platforms": ["shopify", "woocommerce", "shopware", "jtl_shop"],
                "secondary_platforms": ["magento", "oxid", "prestashop"],
                "target_sku_buckets": ["small_26_250", "medium_251_2500"],
                "target_parcel_volume_ranges": ["10-25", "25-50", "50-100"],
                "min_daily_parcels": 10,
                "max_daily_parcels": 100,
                "preferred_fulfillment_statuses": ["self_fulfilled", "mixed"],
                "require_german_relevance": true,
                "require_ecommerce_shop": true,
                "dimension_weights": {
                    "shop_fit": 25.0,
                    "platform_fit": 20.0,
                    "geo_legal_fit": 20.0,
                    "fulfillment_need": 25.0,
                    "reachability_data_quality": 10.0
                },
                "tier_thresholds": {
                    "tier_a_min": 75.0,
                    "tier_b_min": 60.0,
                    "tier_c_min": 40.0
                }
            }'::jsonb
        )
        ON CONFLICT (profile_key) DO NOTHING;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP INDEX IF EXISTS intelligence.idx_entity_profiles_parcel_volume_range;
        DROP INDEX IF EXISTS intelligence.idx_entity_profiles_fulfillment_status;

        ALTER TABLE intelligence.extraction_evidences
            DROP COLUMN IF EXISTS evidence_type;

        ALTER TABLE intelligence.entity_profiles
            DROP COLUMN IF EXISTS growth_signals,
            DROP COLUMN IF EXISTS marketplaces,
            DROP COLUMN IF EXISTS return_process,
            DROP COLUMN IF EXISTS warehouse_type,
            DROP COLUMN IF EXISTS parcel_volume_evidence_type,
            DROP COLUMN IF EXISTS parcel_volume_range,
            DROP COLUMN IF EXISTS daily_parcel_volume,
            DROP COLUMN IF EXISTS fulfillment_status_evidence_type,
            DROP COLUMN IF EXISTS fulfillment_status;

        DROP INDEX IF EXISTS intelligence.uq_icp_profiles_single_active;
        DROP TABLE IF EXISTS intelligence.icp_profiles;
        """
    )
