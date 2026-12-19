import json
import sqlite3
from contextlib import closing

import psycopg
import pytest
from alembic import command

from lumine.store import Store


def write_legacy(path, rows):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, body TEXT NOT NULL)")
        db.executemany("INSERT INTO tasks VALUES (?,?)", rows)


def test_migration_preserves_order_and_only_runs_once(empty_dsn, migration, tmp_path):
    legacy = tmp_path / "agent.db"
    tasks = [
        {
            "id": "z",
            "title": "首个",
            "status": "已完成",
            "history": [{"score": 0}],
            "answer": "中文\n☀️",
        },
        {
            "id": "a",
            "title": "第二个",
            "status": "已暂停",
            "world": {"pending": [{"step": 2}]},
        },
    ]
    write_legacy(legacy, [(t["id"], json.dumps(t)) for t in tasks])
    before = legacy.read_bytes()
    command.upgrade(migration, "head")
    store = Store(empty_dsn)
    assert list(store.load().values()) == tasks
    tasks[0]["answer"] = "updated"
    store.save(tasks[0])
    tasks.append({"id": "b", "title": "新任务", "status": "待运行", "history": []})
    store.save(tasks[-1])
    command.upgrade(migration, "head")
    with pytest.raises(RuntimeError, match="拒绝删除"):
        command.downgrade(migration, "base")
    assert list(Store(empty_dsn).load().values()) == tasks
    assert legacy.read_bytes() == before


@pytest.mark.parametrize(
    "bad", ["not-json", '{"id":"bad"}', '{"id":"other","title":"t","status":"待运行"}']
)
def test_failed_import_is_atomic_and_retryable(empty_dsn, migration, tmp_path, bad):
    legacy = tmp_path / "agent.db"
    valid = {"id": "ok", "title": "test", "status": "待运行"}
    write_legacy(legacy, [("ok", json.dumps(valid)), ("bad", bad)])
    with pytest.raises(ValueError):
        command.upgrade(migration, "head")
    with psycopg.connect(empty_dsn) as db:
        assert db.execute("SELECT to_regclass('tasks')").fetchone()[0] is None
    with closing(sqlite3.connect(legacy)) as db, db:
        db.execute("DELETE FROM tasks WHERE id = 'bad'")
    command.upgrade(migration, "head")
    assert Store(empty_dsn).load() == {"ok": valid}


def test_store_requires_current_schema(empty_dsn, migration):
    with pytest.raises(RuntimeError, match="alembic upgrade head"):
        Store(empty_dsn)
    command.upgrade(migration, "head")
    assert Store(empty_dsn).load() == {}
    command.downgrade(migration, "base")
    with pytest.raises(RuntimeError, match="alembic upgrade head"):
        Store(empty_dsn)
    command.upgrade(migration, "head")
    assert Store(empty_dsn).load() == {}
