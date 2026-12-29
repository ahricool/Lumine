"""Reminders for supervised workbench turns."""

from alembic import op

revision = "0013_native_timer"
down_revision = "0012_supervision"
branch_labels = None
depends_on = None


def upgrade():
    # Legacy and undelivered calls keep their original expiration.
    op.execute("""
        ALTER TABLE native_permits
          ADD COLUMN started_at timestamptz,
          ADD COLUMN remind_after integer,
          ALTER COLUMN expires DROP NOT NULL,
          ADD CONSTRAINT native_timer_sent CHECK
            (expires IS NOT NULL OR (sent AND started_at IS NOT NULL AND rpc_id IS NOT NULL));
    """)


def downgrade():
    op.execute("""
        LOCK TABLE native_permits IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
        IF EXISTS (SELECT FROM native_permits WHERE expires IS NULL) THEN
            RAISE EXCEPTION '请先排空无截止时间的原生调用';
        END IF;
        END $$;
        ALTER TABLE native_permits
          DROP CONSTRAINT native_timer_sent,
          ALTER COLUMN expires SET NOT NULL,
          DROP COLUMN started_at, DROP COLUMN remind_after;
    """)
