"""Remove scheduling limits. Historical receipts and audit data stay intact."""

from alembic import op

revision = "0011_no_caps"
down_revision = "0010_native_threads"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE users DROP COLUMN quota;
        ALTER TABLE scheduler_settings DROP COLUMN capacity;
        UPDATE hosts SET config=config - ARRAY['capacity','call_capacity','pool','pool_capacity'];
        UPDATE agents SET config=config - ARRAY['capacity','call_capacity','pool','pool_capacity'];
        UPDATE task_runs SET reason='', next_check='epoch' WHERE state='queued'
            AND reason IN ('系统并发已满','用户并发配额已满','主机或 Agent 并发已满');
    """)


def downgrade():
    # Retired values are not recoverable. Restore the previous schema defaults.
    op.execute("""
        ALTER TABLE users ADD COLUMN quota int NOT NULL DEFAULT 2 CHECK(quota>=0);
        UPDATE users SET quota=16 WHERE role='admin';
        ALTER TABLE scheduler_settings ADD COLUMN capacity int NOT NULL DEFAULT 16 CHECK(capacity>0);
        UPDATE hosts SET config=config || '{"capacity": 1,"call_capacity": null}'::jsonb;
        UPDATE agents SET config=config || '{"capacity": 1}'::jsonb;
    """)
