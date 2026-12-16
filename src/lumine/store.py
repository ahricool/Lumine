import json
import sqlite3
from contextlib import closing
from pathlib import Path


class Store:
    """Single-process service. Checkpoint one task atomically after each stage."""

    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS tasks (id TEXT PRIMARY KEY, body TEXT NOT NULL)"
            )

    def load(self):
        with closing(sqlite3.connect(self.path)) as db:
            return {
                k: json.loads(body)
                for k, body in db.execute("SELECT id,body FROM tasks ORDER BY rowid")
            }

    def save(self, task):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "INSERT INTO tasks VALUES (?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
                (task["id"], json.dumps(task, ensure_ascii=False)),
            )
