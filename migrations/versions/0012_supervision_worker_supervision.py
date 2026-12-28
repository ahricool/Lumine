"""Bind in-flight calls to the authenticated Worker process across reconnects."""

from alembic import op

revision = "0012_supervision"
down_revision = "0011_no_caps"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE worker_links ADD COLUMN instance text, ADD COLUMN connection text;
        ALTER TABLE native_permits ADD COLUMN rpc_id text, ADD COLUMN prompt jsonb,
            ADD COLUMN stopping boolean NOT NULL DEFAULT false;
    """)


def downgrade():
    op.execute("""
        LOCK TABLE worker_links, native_permits IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
        IF EXISTS (SELECT FROM native_permits WHERE rpc_id IS NOT NULL)
          OR EXISTS (SELECT FROM worker_links JOIN worker_requests USING (session)
                     WHERE instance IS NOT NULL) THEN
            RAISE EXCEPTION '请先排空托管调用';
        END IF;
        END $$;
        ALTER TABLE native_permits DROP COLUMN rpc_id, DROP COLUMN prompt, DROP COLUMN stopping;
        ALTER TABLE worker_links DROP COLUMN instance, DROP COLUMN connection;
    """)
