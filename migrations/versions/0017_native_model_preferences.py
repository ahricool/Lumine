"""Remember explicit model selections separately from shared native history."""

from alembic import op

revision = "0017_native_models"
down_revision = "0016_retire_chats"


def upgrade():
    op.execute("""
        ALTER TABLE native_permits ADD COLUMN selection jsonb;
        CREATE TABLE native_model_preferences (
            owner_id int NOT NULL REFERENCES users ON DELETE CASCADE,
            directory_id int NOT NULL,
            agent_id int NOT NULL,
            thread uuid NOT NULL,
            selection jsonb NOT NULL,
            PRIMARY KEY (owner_id, directory_id, agent_id, thread),
            FOREIGN KEY (directory_id, agent_id)
                REFERENCES directory_agents(directory_id, agent_id) ON DELETE CASCADE
        )
    """)


def downgrade():
    op.execute("""
        DROP TABLE native_model_preferences;
        ALTER TABLE native_permits DROP COLUMN selection
    """)
