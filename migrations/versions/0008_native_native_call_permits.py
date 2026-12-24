"""native call permits

Revision ID: 0008_native
Revises: 0007_sessions
Create Date: 2026-12-23 23:40:23.876499

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0008_native"
down_revision: str | Sequence[str] | None = "0007_sessions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade():
    op.execute("""
        CREATE TABLE native_permits (
            id uuid PRIMARY KEY, owner_id int NOT NULL REFERENCES users,
            host_id int NOT NULL REFERENCES hosts, agent_id int NOT NULL REFERENCES agents,
            directory_id int NOT NULL UNIQUE REFERENCES work_directories,
            link text NOT NULL, expires timestamptz NOT NULL,
            sent boolean NOT NULL DEFAULT false, uncertain boolean NOT NULL DEFAULT false
        );
        CREATE INDEX native_request_key ON audit_logs ((details->>'request')) WHERE action='native.send'
    """)


def downgrade():
    op.execute("""
        LOCK TABLE native_permits IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
        IF EXISTS (SELECT FROM native_permits) THEN
            RAISE EXCEPTION '仍有原生调用，拒绝删除';
        END IF;
        END $$;
        DROP INDEX native_request_key; DROP TABLE native_permits
    """)
