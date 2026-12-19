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
            return dict(db.execute("SELECT id, body FROM tasks ORDER BY seq"))

    def save(self, task):
        with self.connect() as db:
            db.execute(
                """INSERT INTO tasks (id, body) VALUES (%s, %s)
                   ON CONFLICT (id) DO UPDATE SET body = excluded.body""",
                (task["id"], Json(task)),
            )
