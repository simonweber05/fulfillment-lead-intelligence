"""add configurable crm_field_mappings table

Revision ID: 0014_crm_field_mappings
Revises: 0013_users_and_integrations
Create Date: 2026-12-10
"""
from alembic import op

revision = "0014_crm_field_mappings"
down_revision = "0013_users_and_integrations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE intelligence.crm_field_mappings (
            id                          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            public_id                   uuid NOT NULL DEFAULT gen_random_uuid(),
            crm_provider                varchar(50) NOT NULL,
            mappings                    jsonb NOT NULL DEFAULT '[]'::jsonb,
            include_summary_description boolean NOT NULL DEFAULT true,
            created_at                  timestamptz NOT NULL DEFAULT now(),
            updated_at                  timestamptz NOT NULL DEFAULT now(),

            CONSTRAINT uq_crm_field_mappings_public_id UNIQUE (public_id),
            CONSTRAINT uq_crm_field_mappings_provider UNIQUE (crm_provider)
        );

        CREATE TRIGGER trg_crm_field_mappings_updated_at
        BEFORE UPDATE ON intelligence.crm_field_mappings
        FOR EACH ROW EXECUTE FUNCTION registry.set_updated_at();
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS intelligence.crm_field_mappings;
        """
    )
