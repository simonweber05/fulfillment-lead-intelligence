"""create web entities and exclusion public_id

Revision ID: 0002_web_entities
Revises: 0001_domain_registry
Create Date: 2026-12-09
"""
from alembic import op

revision = "0002_web_entities"
down_revision = "0001_domain_registry"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TYPE registry.web_entity_type AS ENUM (
            'standalone_site',
            'hosted_shop'
        );

        CREATE TABLE registry.web_entities (
            id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            public_id           uuid NOT NULL DEFAULT gen_random_uuid(),
            domain_id           bigint NOT NULL
                                    REFERENCES registry.domains(id) ON DELETE CASCADE,
            entity_key          citext NOT NULL,
            canonical_host      citext NOT NULL,
            entity_type         registry.web_entity_type NOT NULL,
            platform            varchar(50),
            platform_tenant_id  text,
            preferred_scheme    varchar(5),
            canonical_url       text NOT NULL,
            first_seen_at       timestamptz NOT NULL DEFAULT now(),
            last_seen_at        timestamptz NOT NULL DEFAULT now(),
            discovery_count     integer NOT NULL DEFAULT 1,
            created_at          timestamptz NOT NULL DEFAULT now(),
            updated_at          timestamptz NOT NULL DEFAULT now(),

            CONSTRAINT uq_web_entities_public_id UNIQUE (public_id),
            CONSTRAINT uq_web_entities_entity_key UNIQUE (entity_key),
            CONSTRAINT chk_web_entities_key_not_blank CHECK (btrim(entity_key::text) <> ''),
            CONSTRAINT chk_web_entities_host_not_blank CHECK (btrim(canonical_host::text) <> ''),
            CONSTRAINT chk_web_entities_url_not_blank CHECK (btrim(canonical_url) <> ''),
            CONSTRAINT chk_web_entities_scheme
                CHECK (preferred_scheme IS NULL OR preferred_scheme IN ('http', 'https')),
            CONSTRAINT chk_web_entities_counts CHECK (discovery_count >= 0),
            CONSTRAINT chk_web_entities_seen_order CHECK (last_seen_at >= first_seen_at)
        );

        CREATE INDEX idx_web_entities_domain
            ON registry.web_entities (domain_id);

        CREATE INDEX idx_web_entities_platform
            ON registry.web_entities (platform)
            WHERE platform IS NOT NULL;

        CREATE TRIGGER trg_web_entities_updated_at
        BEFORE UPDATE ON registry.web_entities
        FOR EACH ROW EXECUTE FUNCTION registry.set_updated_at();

        ALTER TABLE registry.domain_urls
            ADD COLUMN web_entity_id bigint
            REFERENCES registry.web_entities(id) ON DELETE SET NULL;

        CREATE INDEX idx_domain_urls_web_entity
            ON registry.domain_urls (web_entity_id)
            WHERE web_entity_id IS NOT NULL;

        ALTER TABLE registry.domain_discoveries
            ADD COLUMN web_entity_id bigint
            REFERENCES registry.web_entities(id) ON DELETE SET NULL;

        CREATE INDEX idx_domain_discoveries_web_entity
            ON registry.domain_discoveries (web_entity_id, discovered_at DESC)
            WHERE web_entity_id IS NOT NULL;

        ALTER TABLE registry.domain_exclusions
            ADD COLUMN public_id uuid NOT NULL DEFAULT gen_random_uuid();

        ALTER TABLE registry.domain_exclusions
            ADD CONSTRAINT uq_domain_exclusions_public_id UNIQUE (public_id);

        CREATE OR REPLACE FUNCTION registry.upsert_web_entity(
            p_domain_id bigint,
            p_entity_key citext,
            p_canonical_host citext,
            p_entity_type registry.web_entity_type,
            p_canonical_url text,
            p_platform varchar(50) DEFAULT NULL,
            p_platform_tenant_id text DEFAULT NULL,
            p_preferred_scheme varchar(5) DEFAULT NULL,
            p_seen_at timestamptz DEFAULT now()
        )
        RETURNS registry.web_entities
        LANGUAGE plpgsql
        AS $$
        DECLARE
            v_entity registry.web_entities;
        BEGIN
            INSERT INTO registry.web_entities (
                domain_id,
                entity_key,
                canonical_host,
                entity_type,
                platform,
                platform_tenant_id,
                preferred_scheme,
                canonical_url,
                first_seen_at,
                last_seen_at
            )
            VALUES (
                p_domain_id,
                lower(p_entity_key::text)::citext,
                lower(p_canonical_host::text)::citext,
                p_entity_type,
                p_platform,
                p_platform_tenant_id,
                p_preferred_scheme,
                p_canonical_url,
                p_seen_at,
                p_seen_at
            )
            ON CONFLICT (entity_key)
            DO UPDATE SET
                last_seen_at = GREATEST(registry.web_entities.last_seen_at, EXCLUDED.last_seen_at),
                discovery_count = registry.web_entities.discovery_count + 1,
                platform = COALESCE(registry.web_entities.platform, EXCLUDED.platform),
                platform_tenant_id = COALESCE(
                    registry.web_entities.platform_tenant_id,
                    EXCLUDED.platform_tenant_id
                )
            RETURNING * INTO v_entity;

            RETURN v_entity;
        END;
        $$;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP FUNCTION IF EXISTS registry.upsert_web_entity(
            bigint, citext, citext, registry.web_entity_type, text, varchar, text, varchar, timestamptz
        );
        ALTER TABLE registry.domain_exclusions
            DROP CONSTRAINT IF EXISTS uq_domain_exclusions_public_id,
            DROP COLUMN IF EXISTS public_id;
        ALTER TABLE registry.domain_discoveries DROP COLUMN IF EXISTS web_entity_id;
        ALTER TABLE registry.domain_urls DROP COLUMN IF EXISTS web_entity_id;
        DROP TABLE IF EXISTS registry.web_entities;
        DROP TYPE IF EXISTS registry.web_entity_type;
        """
    )