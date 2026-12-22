"""PostgreSQL access. Only the scheduler can update a task with run history."""

import os
from contextlib import contextmanager
from pathlib import Path

import psycopg
from alembic.config import Config
from alembic.script import ScriptDirectory
from psycopg.rows import dict_row, tuple_row
from psycopg.types.json import Json
from psycopg_pool import ConnectionPool

from .signals import Signals, notify


class Store:
    def __init__(self, dsn: str = ""):
        self.dsn = dsn
        self.pool = None
        self.signals = Signals(dsn)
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

    def open_pool(self):
        self.pool = ConnectionPool(
            self.dsn,
            min_size=1,
            max_size=max(2, int(os.getenv("LUMINE_DB_POOL_SIZE") or "12")),
            kwargs={"connect_timeout": 4},
            timeout=5,
            open=True,
        )
        self.signals.start()

    async def close(self):
        await self.signals.close()
        if self.pool:
            self.pool.close()
            self.pool = None

    @contextmanager
    def connect(self, factory=tuple_row):
        with (
            self.pool.connection()
            if self.pool
            else psycopg.connect(self.dsn, connect_timeout=4)
        ) as db:
            db.row_factory = factory
            try:
                yield db
            finally:
                db.row_factory = tuple_row

    def load(self):
        with self.connect() as db:
            return {
                key: self.get(key) if has_run else {**body, "owner_id": owner}
                for key, body, owner, has_run in db.execute(
                    "SELECT id, body, owner_id,EXISTS(SELECT FROM task_runs WHERE task_id=tasks.id) FROM tasks ORDER BY seq"
                )
            }

    def save(self, task):
        with self.connect() as db:
            body = task.copy()
            owner = body.pop("owner_id")
            saved = db.execute(
                """INSERT INTO tasks (id, body, owner_id) VALUES (%s, %s, %s)
                   ON CONFLICT (id) DO UPDATE SET body = excluded.body
                   WHERE tasks.owner_id = excluded.owner_id AND NOT EXISTS (SELECT FROM task_runs WHERE task_id=tasks.id)""",
                (task["id"], Json(body), owner),
            )
            if not saved.rowcount:
                raise ValueError("任务归属不匹配")

    def session(self):
        return self.connect(dict_row)

    def get(self, key, uid=None):
        with self.session() as db:
            return fetch(db, key, uid)


STATES = {
    "pending": "待运行",
    "queued": "排队中",
    "assigned": "已分配",
    "starting": "启动中",
    "running": "运行中",
    "pausing": "暂停中",
    "paused": "已暂停",
    "waiting": "等待确认",
    "cancelling": "取消中",
    "cancelled": "已取消",
    "completed": "已完成",
    "failed": "失败",
    "timeout": "已超时",
    "interrupted": "已中断",
}
ACTIVE = ("assigned", "starting", "running", "pausing", "cancelling")


def codex_identity(task):
    # 0002 checkpoints predate actual_model. Only a recorded CLI provider
    # together with a concrete, consistent name is evidence of model identity.
    model = task.get("model")
    provider = task.get("codex_provider")
    if (
        isinstance(model, str)
        and model.strip()
        and not any(c.isspace() for c in model)
        and model not in {"默认模型", "待分配", "未知", "未报告"}
        and isinstance(provider, str)
        and provider.strip()
        and task.get("actual_model", model) == model
    ):
        return model
    return None


def fetch(db, key, uid=None, lock=False, known_rounds=None):
    row = db.execute(
        "SELECT body,owner_id FROM tasks WHERE id=%s"
        + (" AND owner_id=%s" if uid is not None else "")
        + (" FOR UPDATE" if lock else ""),
        (key, uid) if uid is not None else (key,),
    ).fetchone()
    if not row:
        raise KeyError(key)
    task = dict(row["body"], owner_id=row["owner_id"])
    if task.pop("_archived_rounds", None) is not None:
        saved = db.execute(
            "SELECT rounds FROM rsi_history WHERE task_id=%s AND count<>%s",
            (key, known_rounds if known_rounds is not None else -1),
        ).fetchone()
        if saved:
            task["history"] = saved["rounds"]
    if model := codex_identity(task):
        task.setdefault("actual_model", model)
    last = db.execute(
        """SELECT id,state,reason,calls,attempt,EXISTS(SELECT 1 FROM usage_records WHERE run_id=r.id AND state='abandoned') abandoned,
        ARRAY(SELECT u.id FROM usage_records u WHERE u.run_id=r.id AND u.state='unknown' ORDER BY u.id) unresolved
        FROM task_runs r WHERE task_id=%s ORDER BY id DESC LIMIT 1""",
        (key,),
    ).fetchone()
    if last:
        task.update(
            status=STATES[last["state"]], state=last["state"], run_id=last["id"]
        )
        if last["abandoned"]:
            task["abandoned"] = True
        if last["unresolved"]:
            task["unresolved"] = last["unresolved"]
        if last["reason"]:
            task["stage"] = last["reason"]
            if last["state"] in ("failed", "timeout", "interrupted", "waiting"):
                task["error"] = last["reason"]
    else:
        task["state"] = next(
            (k for k, v in STATES.items() if v == task["status"]), "pending"
        )
    return task


def checkpoint(db, task):
    from .resources import scrub

    # Finished RSI trees are immutable. Avoid rewriting them on every branch update.
    history = task.get("history")
    if history:
        previous = db.execute(
            "select count from rsi_history where task_id=%s", (task["id"],)
        ).fetchone()
        if not previous or previous["count"] != len(history):
            db.execute(
                """INSERT INTO rsi_history(task_id,rounds,count) VALUES (%s,%s,%s)
                 ON CONFLICT(task_id) DO UPDATE SET rounds=excluded.rounds,count=excluded.count""",
                (task["id"], Json(scrub(history)), len(history)),
            )
        task = {**task, "_archived_rounds": len(history)}
        task.pop("history")
    db.execute(
        "UPDATE tasks SET body=%s WHERE id=%s AND owner_id=%s",
        (
            Json(
                scrub(
                    {
                        k: v
                        for k, v in task.items()
                        if k not in ("owner_id", "run_id", "state", "unresolved")
                    }
                )
            ),
            task["id"],
            task["owner_id"],
        ),
    )


def event(db, run, kind, message):
    from .resources import scrub

    if kind in {"queued", "release", "paused", "cancelled"}:
        notify(db, "queue")
    if kind in {"pausing", "cancelling"} and run.get("host_id"):
        notify(db, f"host:{run['host_id']}")
    # Serialize ID allocation per account so SSE cursors follow commit order.
    db.execute(
        """WITH guard AS MATERIALIZED (SELECT pg_advisory_xact_lock(70703,%s),pg_notify('lumine',%s))
        INSERT INTO run_events(task_id,run_id,owner_id,kind,message)
        SELECT %s,%s,%s,%s,%s FROM guard""",
        (
            run["owner_id"],
            f"user:{run['owner_id']}",
            run["task_id"],
            run.get("id"),
            run["owner_id"],
            kind,
            scrub(message)[:2000],
        ),
    )
    if kind in (*STATES, "queue"):
        from .chat_stream import sync_run

        sync_run(db, run, kind)
