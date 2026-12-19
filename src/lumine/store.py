"""PostgreSQL checkpoints for the single-process task runner."""

from pathlib import Path

import psycopg
from alembic.config import Config
from alembic.script import ScriptDirectory
from psycopg.types.json import Json


class Store:
    def __init__(self, dsn: str = ""):
        self.dsn = dsn
        config = Config(Path(__file__).resolve().parents[2] / "alembic.ini")
        head = ScriptDirectory.from_config(config).get_current_head()
        try:
            with self.connect() as db:
                versions = db.execute(
                    "SELECT version_num FROM alembic_version"
                ).fetchall()
        except psycopg.errors.UndefinedTable:
            versions = []
        if versions != [(head,)]:
            raise RuntimeError("数据库版本不匹配，请先运行 alembic upgrade head。")

    def connect(self):
        return psycopg.connect(self.dsn, connect_timeout=4)

    def load(self):
        with self.connect() as db:
            return {
                key: {**body, "owner_id": owner}
                for key, body, owner in db.execute(
                    "SELECT id, body, owner_id FROM tasks ORDER BY seq"
                )
            }

    def save(self, task):
        with self.connect() as db:
            body = task.copy()
            owner = body.pop("owner_id")
            saved = db.execute(
                """INSERT INTO tasks (id, body, owner_id) VALUES (%s, %s, %s)
                   ON CONFLICT (id) DO UPDATE SET body = excluded.body
                   WHERE tasks.owner_id = excluded.owner_id""",
                (task["id"], Json(body), owner),
            )
            if not saved.rowcount:
                raise ValueError("任务归属不匹配")
