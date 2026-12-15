"""add password_reset_tokens table

Revision ID: 0015_password_reset_tokens
Revises: 0014_crm_field_mappings
Create Date: 2026-12-15
"""
from alembic import op

revision = "0015_password_reset_tokens"
down_revision = "0014_crm_field_mappings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE intelligence.password_reset_tokens (
            id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            user_id         bigint NOT NULL
                                REFERENCES intelligence.users(id) ON DELETE CASCADE,
            token_hash      varchar(64) NOT NULL,
            expires_at      timestamptz NOT NULL,
            used_at         timestamptz,
            created_at      timestamptz NOT NULL DEFAULT now(),

            CONSTRAINT uq_password_reset_tokens_token_hash UNIQUE (token_hash)
        );

        CREATE INDEX idx_password_reset_tokens_user_id
            ON intelligence.password_reset_tokens (user_id);

        CREATE INDEX idx_password_reset_tokens_expires_at
            ON intelligence.password_reset_tokens (expires_at);
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS intelligence.password_reset_tokens;
        """
    )
