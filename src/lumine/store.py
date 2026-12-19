"""PostgreSQL checkpoints for the single-process task runner."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import psycopg
from psycopg.types.json import Json


class Store:
    def __init__(self, dsn: str = "", legacy: Path | None = None):
        self.dsn = dsn
        with self.connect() as db:
            # Creation and the one-time import commit together. Never replay old
            # SQLite snapshots over newer PostgreSQL checkpoints on restart.
            if db.execute("SELECT to_regclass('tasks')").fetchone()[0] is None:
                db.execute(
                    """CREATE TABLE tasks (
                        seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                        id text UNIQUE NOT NULL,
                        body json NOT NULL
                    )"""
                )
                if legacy and legacy.is_file():
                    uri = legacy.resolve().as_uri() + "?mode=ro"
                    with closing(sqlite3.connect(uri, uri=True)) as source:
                        for key, body in source.execute(
                            "SELECT id, body FROM tasks ORDER BY rowid"
                        ):
                            if json.loads(body)["id"] != key:
                                raise ValueError(
                                    "旧数据库中的任务 ID 不匹配，导入已中止。"
                                )
                            db.execute(
                                "INSERT INTO tasks (id, body) VALUES (%s, %s)",
                                (key, body),
                            )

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
