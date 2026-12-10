"""add users, user_sessions, and app_integrations tables

Revision ID: 0013_users_and_integrations
Revises: 0012_sku_and_monthly_orders
Create Date: 2026-12-10
"""
from alembic import op

revision = "0013_users_and_integrations"
down_revision = "0012_sku_and_monthly_orders"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE intelligence.users (
            id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            public_id       uuid NOT NULL DEFAULT gen_random_uuid(),
            email           varchar(255) NOT NULL,
            full_name       varchar(160) NOT NULL,
            company_name    varchar(200),
            password_hash   text NOT NULL,
            is_active       boolean NOT NULL DEFAULT true,
            created_at      timestamptz NOT NULL DEFAULT now(),
            updated_at      timestamptz NOT NULL DEFAULT now(),

            CONSTRAINT uq_users_public_id UNIQUE (public_id),
            CONSTRAINT uq_users_email UNIQUE (email)
        );

        CREATE TRIGGER trg_users_updated_at
        BEFORE UPDATE ON intelligence.users
        FOR EACH ROW EXECUTE FUNCTION registry.set_updated_at();

        CREATE TABLE intelligence.user_sessions (
            id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            user_id         bigint NOT NULL
                                REFERENCES intelligence.users(id) ON DELETE CASCADE,
            token_hash      varchar(64) NOT NULL,
            expires_at      timestamptz NOT NULL,
            created_at      timestamptz NOT NULL DEFAULT now(),

            CONSTRAINT uq_user_sessions_token_hash UNIQUE (token_hash)
        );

        CREATE INDEX idx_user_sessions_user_id
            ON intelligence.user_sessions (user_id);

        CREATE INDEX idx_user_sessions_expires_at
            ON intelligence.user_sessions (expires_at);

        CREATE TABLE intelligence.app_integrations (
            id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            public_id       uuid NOT NULL DEFAULT gen_random_uuid(),
            user_id         bigint NOT NULL
                                REFERENCES intelligence.users(id) ON DELETE CASCADE,
            provider        varchar(50) NOT NULL,
            display_name    varchar(120) NOT NULL,
            is_connected    boolean NOT NULL DEFAULT false,
            credentials     jsonb NOT NULL DEFAULT '{}'::jsonb,
            settings        jsonb NOT NULL DEFAULT '{}'::jsonb,
            last_tested_at  timestamptz,
            last_error      text,
            created_at      timestamptz NOT NULL DEFAULT now(),
            updated_at      timestamptz NOT NULL DEFAULT now(),

            CONSTRAINT uq_app_integrations_public_id UNIQUE (public_id),
            CONSTRAINT uq_app_integrations_user_provider UNIQUE (user_id, provider)
        );

        CREATE TRIGGER trg_app_integrations_updated_at
        BEFORE UPDATE ON intelligence.app_integrations
        FOR EACH ROW EXECUTE FUNCTION registry.set_updated_at();
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS intelligence.app_integrations;
        DROP TABLE IF EXISTS intelligence.user_sessions;
        DROP TABLE IF EXISTS intelligence.users;
        """
    )
