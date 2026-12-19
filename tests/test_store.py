import json
import sqlite3
from contextlib import closing

import psycopg
import pytest

from lumine.store import Store


def test_migration_preserves_order_and_only_runs_once(dsn, tmp_path):
    legacy = tmp_path / "agent.db"
    tasks = [
        {"id": "z", "history": [{"score": 0}], "answer": "中文\n☀️"},
        {"id": "a", "status": "已暂停", "world": {"pending": [{"step": 2}]}},
    ]
    with closing(sqlite3.connect(legacy)) as db, db:
        db.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, body TEXT NOT NULL)")
        db.executemany(
            "INSERT INTO tasks VALUES (?,?)", [(t["id"], json.dumps(t)) for t in tasks]
        )
    before = legacy.read_bytes()
    store = Store(dsn, legacy)
    assert list(store.load().values()) == tasks
    tasks[0]["answer"] = "updated"
    store.save(tasks[0])
    tasks.append({"id": "b", "history": []})
    store.save(tasks[-1])
    assert list(Store(dsn, legacy).load().values()) == tasks
    assert legacy.read_bytes() == before


def test_failed_import_is_atomic(dsn, tmp_path):
    legacy = tmp_path / "agent.db"
    with closing(sqlite3.connect(legacy)) as db, db:
        db.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, body TEXT NOT NULL)")
        db.executemany(
            "INSERT INTO tasks VALUES (?,?)",
            [("ok", '{"id":"ok"}'), ("bad", "not-json")],
        )
    with pytest.raises(ValueError):
        Store(dsn, legacy)
    with psycopg.connect(dsn) as pg:
        assert pg.execute("SELECT to_regclass('tasks')").fetchone()[0] is None
