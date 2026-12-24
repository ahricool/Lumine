"""Durable call permits. A lost execution lease never proves a remote stop."""

import os

from psycopg.types.json import Jsonb

from .model import ModelError
from .store import event


def call_capacity(cfg):
    limit = (
        cfg.get("call_capacity")
        or (3 if cfg["runtime"] == "api" else 1) * cfg["capacity"]
    )
    if cfg["runtime"] == "codex" and cfg["reference"] == "ENV":
        try:
            legacy = max(1, int(os.getenv("LUMINE_CODEX_CONCURRENCY") or "1"))
        except ValueError:
            legacy = 1
        limit = min(cfg.get("call_capacity") or legacy, legacy)
    return limit


def reserve(db, row, method):
    if row["calls"] >= row["snapshot"]["calls"]:
        raise ModelError("本次调用预算已用尽")
    host_id = row["host_id"]
    cfg = db.execute(
        "SELECT config FROM hosts WHERE id=%s FOR SHARE", (host_id,)
    ).fetchone()["config"]
    # Keep the same per-host lock across control center versions.
    db.execute("SELECT pg_advisory_xact_lock(70704,hashtext(%s))", (f"h:{host_id}",))
    busy = db.execute(
        """SELECT (SELECT count(*) FROM native_permits WHERE host_id=%s)+count(*) AS used FROM usage_records
        WHERE host_id=%s AND NOT stopped AND state IN ('reserved','sent','running','unknown')""",
        (host_id, host_id),
    ).fetchone()["used"]
    if busy >= call_capacity(cfg):
        return None
    return db.execute(
        """INSERT INTO usage_records(run_id,epoch,host_id,agent_id,runtime,operation,state)
        VALUES(%s,%s,%s,%s,%s,%s,'reserved') RETURNING id""",
        (
            row["id"],
            row["epoch"],
            host_id,
            row["agent_id"],
            row["snapshot"].get("agent", {}).get("engine", cfg["runtime"]),
            method,
        ),
    ).fetchone()["id"]


def account(db, row, usage):
    db.execute(
        "UPDATE task_runs SET calls=calls+1,inflight=inflight+1 WHERE id=%s",
        (row["id"],),
    )
    event(db, row, "call", f"调用 #{usage} · 请求已交给执行适配器")


def mark_sent(db, row, usage):
    if row["calls"] >= row["snapshot"]["calls"]:
        raise ModelError("本次调用预算已用尽")
    if not db.execute(
        """UPDATE usage_records SET state='sent',sent_at=clock_timestamp()
        WHERE id=%s AND run_id=%s AND epoch=%s AND state='reserved'""",
        (usage, row["id"], row["epoch"]),
    ).rowcount:
        raise ValueError("调用已过期")
    account(db, row, usage)


def reconcile(db, row):
    """Called under the Run lock before any transition out of an active epoch."""
    args = (row["id"], row["epoch"])
    db.execute(
        """UPDATE usage_records SET state='cancelled',stopped=true,ended_at=clock_timestamp()
        WHERE run_id=%s AND epoch=%s AND state='reserved'""",
        args,
    )
    db.execute(
        """UPDATE usage_records SET state='unknown'
        WHERE run_id=%s AND (epoch=%s OR epoch IS NULL) AND state IN ('legacy','sent','running','received')
        AND (state<>'legacy' OR ended_at IS NULL)""",
        args,
    )
    if (
        row["inflight"]
        and not db.execute(
            "SELECT 1 FROM usage_records WHERE run_id=%s AND state='unknown'",
            (row["id"],),
        ).fetchone()
    ):
        db.execute(
            """INSERT INTO usage_records(run_id,operation,epoch,host_id,agent_id,runtime,state)
            VALUES(%s,'legacy',%s,%s,%s,%s,'unknown')""",
            (
                *args,
                row["host_id"],
                row["agent_id"],
                row["snapshot"]
                .get("agent", {})
                .get("engine", row["snapshot"]["host"]["runtime"]),
            ),
        )
    return bool(
        db.execute(
            "SELECT 1 FROM usage_records WHERE run_id=%s AND state='unknown'",
            (row["id"],),
        ).fetchone()
    )


def confirm(db, task, action, expected, ids):
    pending = task.get("unresolved", [])
    if pending:
        if (
            action not in ("confirm", "abandon")
            or expected != task["run_id"]
            or sorted(ids or []) != pending
        ):
            raise ValueError("上次调用结果未知，请核对原运行与全部调用后单独确认")
        state = "confirmed" if action == "confirm" else "abandoned"
        changed = db.execute(
            """UPDATE usage_records SET state=%s,confirmed_at=clock_timestamp(),stopped=true
            WHERE run_id=%s AND id=ANY(%s) AND state='unknown'""",
            (state, expected, pending),
        )
        if changed.rowcount != len(pending):
            raise ValueError("确认已失效")
        db.execute("UPDATE task_runs SET inflight=0 WHERE id=%s", (expected,))
        db.execute(
            "INSERT INTO audit_logs(actor,action,details) VALUES(%s,%s,%s)",
            (
                task["owner_id"],
                "calls." + action,
                Jsonb({"run_id": expected, "call_ids": pending}),
            ),
        )
        event(
            db,
            {"id": expected, "owner_id": task["owner_id"], "task_id": task["id"]},
            action,
            "已人工核对终止并"
            + ("授权再次执行" if action == "confirm" else "放弃任务")
            + " · "
            + str(pending),
        )
    elif (
        ids
        or action == "abandon"
        or (action == "confirm" and task.get("run_id") != expected)
    ):
        raise ValueError("确认对象已变更")
