"""add account lockout fields and session metadata

Revision ID: 0016_account_security_sessions
Revises: 0015_password_reset_tokens
Create Date: 2026-12-15
"""
from alembic import op

revision = "0016_account_security_sessions"
down_revision = "0015_password_reset_tokens"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE intelligence.users
            ADD COLUMN failed_login_attempts integer NOT NULL DEFAULT 0,
            ADD COLUMN locked_until timestamptz,
            ADD COLUMN last_login_at timestamptz,
            ADD COLUMN password_changed_at timestamptz;

        ALTER TABLE intelligence.user_sessions
            ADD COLUMN public_id uuid NOT NULL DEFAULT gen_random_uuid(),
            ADD COLUMN last_used_at timestamptz NOT NULL DEFAULT now(),
            ADD COLUMN ip_address varchar(64),
            ADD COLUMN user_agent varchar(255);

        ALTER TABLE intelligence.user_sessions
            ADD CONSTRAINT uq_user_sessions_public_id UNIQUE (public_id);
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE intelligence.user_sessions
            DROP CONSTRAINT IF EXISTS uq_user_sessions_public_id,
            DROP COLUMN IF EXISTS user_agent,
            DROP COLUMN IF EXISTS ip_address,
            DROP COLUMN IF EXISTS last_used_at,
            DROP COLUMN IF EXISTS public_id;

        ALTER TABLE intelligence.users
            DROP COLUMN IF EXISTS password_changed_at,
            DROP COLUMN IF EXISTS last_login_at,
            DROP COLUMN IF EXISTS locked_until,
            DROP COLUMN IF EXISTS failed_login_attempts;
        """
    )
