"""Scope native permits to a CLI session, keeping unassigned starts independent."""

from alembic import op

revision = "0010_native_threads"
down_revision = "0009_native_cache"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE native_permits
            DROP CONSTRAINT native_permits_directory_id_key,
            ADD COLUMN thread uuid,
            ADD COLUMN engine text;
        UPDATE native_permits p SET engine=coalesce(a.config->>'engine','codex')
            FROM agents a WHERE a.id=p.agent_id;
        ALTER TABLE native_permits
            ALTER COLUMN engine SET NOT NULL,
            ADD CONSTRAINT native_permits_session_key UNIQUE(directory_id, engine, thread);
        DELETE FROM native_cache WHERE payload->>'busy' = 'true';
    """)


def downgrade():
    op.execute("""
        LOCK TABLE native_permits IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
        IF EXISTS (SELECT FROM native_permits) THEN
            RAISE EXCEPTION '仍有原生调用，拒绝删除会话标识';
        END IF;
        END $$;
        ALTER TABLE native_permits
            DROP COLUMN thread, DROP COLUMN engine,
            ADD CONSTRAINT native_permits_directory_id_key UNIQUE(directory_id);
    """)
