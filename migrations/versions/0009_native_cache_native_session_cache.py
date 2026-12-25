"""Disposable native directory indexes and recent message pages."""

from alembic import op

revision = "0009_native_cache"
down_revision = "0008_native"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE native_cache (
            directory_id int NOT NULL,
            agent_id int NOT NULL,
            thread text NOT NULL,
            payload jsonb,
            version uuid,
            generation bigint GENERATED ALWAYS AS IDENTITY,
            refresh_at timestamptz NOT NULL,
            PRIMARY KEY (directory_id, agent_id, thread),
            FOREIGN KEY (directory_id, agent_id)
                REFERENCES directory_agents(directory_id, agent_id) ON DELETE CASCADE
        )
    """)


def downgrade():
    op.execute("DROP TABLE native_cache")
