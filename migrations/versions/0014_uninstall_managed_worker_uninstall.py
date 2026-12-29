"""Track explicit managed Worker removal independently of deployment failures."""

from alembic import op

revision = "0014_uninstall"
down_revision = "0013_native_timer"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE worker_deployments DROP CONSTRAINT worker_deployments_state_check,
            ADD CHECK (state IN ('queued','deploying','connecting','ready','failed',
                'uninstall_queued','uninstalling','uninstall_failed','uninstalled'));
    """)


def downgrade():
    op.execute("""
        LOCK TABLE worker_deployments IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
            IF EXISTS(SELECT FROM worker_deployments
                WHERE state IN ('uninstall_queued','uninstalling','uninstall_failed')) THEN
                RAISE EXCEPTION '请先完成 Worker 卸载';
            END IF;
        END $$;
        UPDATE worker_deployments SET state='failed',error='Worker 已卸载，如需使用请重新部署'
            WHERE state='uninstalled';
        ALTER TABLE worker_deployments DROP CONSTRAINT worker_deployments_state_check,
            ADD CHECK (state IN ('queued','deploying','connecting','ready','failed'));
    """)
