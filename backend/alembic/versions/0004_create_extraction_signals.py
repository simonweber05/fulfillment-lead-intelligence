"""create intelligence schema and extraction tables

Revision ID: 0004_extraction_signals
Revises: 0003_crawler_snapshots
Create Date: 2026-12-09
"""
from alembic import op

revision = "0004_extraction_signals"
down_revision = "0003_crawler_snapshots"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE SCHEMA IF NOT EXISTS intelligence;

        CREATE TYPE intelligence.signal_category AS ENUM (
            'shop_detection',
            'platform',
            'company_identity',
            'contact',
            'address',
            'shipping_carrier',
            'fulfillment_indicator',
            'catalog_scale'
        );

        CREATE TABLE intelligence.entity_profiles (
            id                          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            public_id                   uuid NOT NULL DEFAULT gen_random_uuid(),
            domain_id                   bigint NOT NULL
                                            REFERENCES registry.domains(id) ON DELETE CASCADE,
            web_entity_id               bigint NOT NULL
                                            REFERENCES registry.web_entities(id) ON DELETE CASCADE,
            latest_crawl_run_id         bigint
                                            REFERENCES crawler.crawl_runs(id) ON DELETE SET NULL,
            is_ecommerce_shop           boolean NOT NULL DEFAULT false,
            shop_confidence             numeric(4, 3) NOT NULL DEFAULT 0.000,
            detected_platform           varchar(64),
            platform_confidence         numeric(4, 3) NOT NULL DEFAULT 0.000,
            is_german_relevant          boolean NOT NULL DEFAULT false,
            legal_name                  text,
            legal_form                  varchar(64),
            vat_id                      varchar(32),
            registration_court          text,
            registration_number         varchar(64),
            contact_emails              jsonb NOT NULL DEFAULT '[]'::jsonb,
            contact_phones              jsonb NOT NULL DEFAULT '[]'::jsonb,
            street_address              text,
            postal_code                 varchar(12),
            city                        text,
            country_code                varchar(2),
            shipping_carriers           jsonb NOT NULL DEFAULT '[]'::jsonb,
            fulfillment_signals         jsonb NOT NULL DEFAULT '{}'::jsonb,
            estimated_sku_bucket        varchar(32) NOT NULL DEFAULT 'unknown',
            extracted_at                timestamptz NOT NULL DEFAULT now(),
            created_at                  timestamptz NOT NULL DEFAULT now(),
            updated_at                  timestamptz NOT NULL DEFAULT now(),

            CONSTRAINT uq_entity_profiles_public_id UNIQUE (public_id),
            CONSTRAINT uq_entity_profiles_web_entity UNIQUE (web_entity_id),
            CONSTRAINT chk_entity_profiles_shop_conf
                CHECK (shop_confidence >= 0 AND shop_confidence <= 1),
            CONSTRAINT chk_entity_profiles_platform_conf
                CHECK (platform_confidence >= 0 AND platform_confidence <= 1)
        );

        CREATE INDEX idx_entity_profiles_domain
            ON intelligence.entity_profiles (domain_id);

        CREATE INDEX idx_entity_profiles_shop_platform
            ON intelligence.entity_profiles (is_ecommerce_shop, detected_platform);

        CREATE TRIGGER trg_entity_profiles_updated_at
        BEFORE UPDATE ON intelligence.entity_profiles
        FOR EACH ROW EXECUTE FUNCTION registry.set_updated_at();

        CREATE TABLE intelligence.extraction_evidences (
            id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            public_id           uuid NOT NULL DEFAULT gen_random_uuid(),
            entity_profile_id   bigint NOT NULL
                                    REFERENCES intelligence.entity_profiles(id) ON DELETE CASCADE,
            web_entity_id       bigint NOT NULL
                                    REFERENCES registry.web_entities(id) ON DELETE CASCADE,
            crawl_run_id        bigint
                                    REFERENCES crawler.crawl_runs(id) ON DELETE SET NULL,
            fetched_page_id     bigint
                                    REFERENCES crawler.fetched_pages(id) ON DELETE SET NULL,
            signal_category     intelligence.signal_category NOT NULL,
            signal_key          varchar(80) NOT NULL,
            signal_value        text NOT NULL,
            confidence          numeric(4, 3) NOT NULL DEFAULT 0.500,
            source_url          text NOT NULL,
            page_category       varchar(32) NOT NULL,
            evidence_snippet    text NOT NULL,
            created_at          timestamptz NOT NULL DEFAULT now(),

            CONSTRAINT uq_extraction_evidences_public_id UNIQUE (public_id),
            CONSTRAINT chk_extraction_evidences_conf
                CHECK (confidence >= 0 AND confidence <= 1)
        );

        CREATE INDEX idx_extraction_evidences_profile
            ON intelligence.extraction_evidences (entity_profile_id);

        CREATE INDEX idx_extraction_evidences_entity_cat
            ON intelligence.extraction_evidences (web_entity_id, signal_category);
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS intelligence.extraction_evidences;
        DROP TABLE IF EXISTS intelligence.entity_profiles;
        DROP TYPE IF EXISTS intelligence.signal_category;
        DROP SCHEMA IF EXISTS intelligence;
        """
    )