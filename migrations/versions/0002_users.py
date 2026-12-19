"""Seed the FA administrator and assign all existing tasks to that account."""

import sqlalchemy as sa
from alembic import op

revision = "0002_users"
down_revision = "0001_tasks"


def upgrade():
    op.execute("""
        CREATE TABLE users (
            id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            username varchar(64) NOT NULL CHECK (btrim(username) <> ''),
            email varchar(255) UNIQUE NOT NULL CHECK (email = lower(btrim(email)) AND email <> ''),
            role text NOT NULL CHECK (role IN ('admin', 'user')),
            password_hash text,
            session_version integer NOT NULL DEFAULT 0,
            gender text NOT NULL DEFAULT 'unknown' CHECK (gender IN ('male','female','unknown')),
            avatar_version text,
            avatar bytea,
            created_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute(
        "INSERT INTO users (username, email, role) VALUES ('Ahri', 'whoreahri@gmail.com', 'admin')"
    )
    op.execute("ALTER TABLE tasks ADD COLUMN owner_id integer REFERENCES users(id)")
    op.execute("UPDATE tasks SET owner_id = (SELECT id FROM users)")
    op.execute("ALTER TABLE tasks ALTER COLUMN owner_id SET NOT NULL")
    op.create_index("ix_tasks_owner_seq", "tasks", ["owner_id", "seq"])


def downgrade():
    op.execute("LOCK TABLE tasks, users IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(
        sa.text("""
        SELECT EXISTS (SELECT FROM tasks) OR count(*) <> 1 OR
               bool_or(password_hash IS NOT NULL OR avatar IS NOT NULL OR
                       username <> 'Ahri' OR email <> 'whoreahri@gmail.com' OR
                       gender <> 'unknown' OR role <> 'admin')
        FROM users
    """)
    ):
        raise RuntimeError("已有用户数据或任务，拒绝删除账户和任务归属。")
    op.drop_column("tasks", "owner_id")
    op.drop_table("users")
