"""Create ordered PostgreSQL checkpoints and import the legacy SQLite file once."""

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision = "0001_tasks"
down_revision = None


def upgrade() -> None:
    tasks = op.create_table(
        "tasks",
        sa.Column("seq", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("id", sa.Text(), unique=True, nullable=False),
        sa.Column("body", sa.JSON(), nullable=False),
    )
    legacy = Path(os.environ.get("LUMINE_DB", "data/agent.db"))
    if not legacy.exists():
        return
    uri = legacy.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as source:
        for key, body in source.execute("SELECT id, body FROM tasks ORDER BY rowid"):
            task = json.loads(body)
            if (
                not isinstance(task, dict)
                or task.get("id") != key
                or any(
                    not isinstance(task.get(k), str) or not task[k].strip()
                    for k in ("id", "title", "status")
                )
            ):
                raise ValueError("旧数据库中的任务 ID 不匹配或记录不完整，导入已中止。")
            op.get_bind().execute(tasks.insert().values(id=key, body=task))


def downgrade() -> None:
    op.execute("LOCK TABLE tasks IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT FROM tasks)")):
        raise RuntimeError("任务表中已有记录，拒绝删除任务历史。")
    op.drop_table("tasks")
