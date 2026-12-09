"""create intelligence.crm_sync_records table

Revision ID: 0007_crm_sync_records
Revises: 0006_decision_makers
Create Date: 2026-12-09
"""
from alembic import op

revision = "0007_crm_sync_records"
down_revision = "0006_decision_makers"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TYPE intelligence.crm_sync_status AS ENUM (
            'synced',
            'failed'
        );

        CREATE TABLE intelligence.crm_sync_records (
            id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            public_id           uuid NOT NULL DEFAULT gen_random_uuid(),
            domain_id           bigint NOT NULL
                                    REFERENCES registry.domains(id) ON DELETE CASCADE,
            web_entity_id       bigint NOT NULL
                                    REFERENCES registry.web_entities(id) ON DELETE CASCADE,
            lead_score_id       bigint NOT NULL
                                    REFERENCES intelligence.lead_scores(id) ON DELETE CASCADE,
            crm_provider        varchar(50) NOT NULL,
            external_object_id  text,
            sync_status         intelligence.crm_sync_status NOT NULL,
            last_action         varchar(24) NOT NULL,
            payload_hash        varchar(64) NOT NULL,
            last_error          text,
            synced_at           timestamptz NOT NULL DEFAULT now(),
            created_at          timestamptz NOT NULL DEFAULT now(),
            updated_at          timestamptz NOT NULL DEFAULT now(),

            CONSTRAINT uq_crm_sync_records_public_id UNIQUE (public_id),
            CONSTRAINT uq_crm_sync_records_provider_domain UNIQUE (crm_provider, domain_id)
        );

        CREATE INDEX idx_crm_sync_records_status
            ON intelligence.crm_sync_records (crm_provider, sync_status, synced_at DESC);

        CREATE TRIGGER trg_crm_sync_records_updated_at
        BEFORE UPDATE ON intelligence.crm_sync_records
        FOR EACH ROW EXECUTE FUNCTION registry.set_updated_at();
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS intelligence.crm_sync_records;
        DROP TYPE IF EXISTS intelligence.crm_sync_status;
        """
    )
