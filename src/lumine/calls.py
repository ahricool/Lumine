"""Durable call permits. A lost execution lease never proves a remote stop."""

import os

import asyncssh
from psycopg.types.json import Jsonb

from .model import ModelError
from .resources import digest
from .store import event


def capacities(cfg):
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
    return limit, cfg.get("pool_capacity") or limit


def ssh_identity(host_key, username):
    # OpenSSH comments and whitespace are not part of the pinned key.
    try:
        exported = asyncssh.import_public_key(host_key).export_public_key().decode()
        canonical = " ".join(exported.split()[:2])
    except (ValueError, asyncssh.KeyImportError):
        # An invalid idle Host must not block inventory of unrelated accounts.
        canonical = host_key.strip()
    return digest(["ssh", canonical, username])


def identity(client, cfg):
    # Private comparison key only. Never serialize this column in an API.
    if cfg["runtime"] == "api" and getattr(client, "key", None):
        return digest(["api", client.key])
    if cfg["transport"] == "ssh" and hasattr(client, "ssh"):
        return ssh_identity(client.ssh.host_key, client.ssh.username)
    return digest(["resource", cfg["reference"]])


def configured_identity(cfg, *, aliases=None):
    ref = cfg["reference"]
    prefix = "LUMINE_RESOURCE_" + ref + "_"
    if cfg["runtime"] == "api":
        key = os.getenv("LUMINE_API_KEY" if ref == "ENV" else prefix + "API_KEY")
        if key:
            return digest(["api", key])
    if cfg["transport"] == "ssh":
        host_key = os.getenv(
            "LUMINE_SSH_HOST_KEY" if ref == "ENV" else prefix + "HOST_KEY", ""
        )
        username = os.getenv(
            "LLM_CLI_SSH_USERNAME" if ref == "ENV" else prefix + "USERNAME", ""
        )
        if host_key and username:
            key = ssh_identity(host_key, username)
            if aliases is not None:
                # Include live permits created by 0004 with raw key comments.
                aliases.setdefault(key, set()).add(
                    digest(["ssh", host_key.strip(), username])
                )
            return key
    return digest(["resource", ref])


def pool_limits(configs, *, aliases=None):
    # The strictest member still counts when idle. A shared key cannot be
    # used to bypass an account cap by registering a second reference.
    limits = {}
    for cfg in configs:
        credential = configured_identity(cfg, aliases=aliases)
        if cfg["archived"]:
            continue
        limit = capacities(cfg)[1]
        for key in (
            ("pool", cfg.get("pool")),
            ("credential", credential),
        ):
            if key[1]:
                limits[key] = min(limit, limits.get(key, limit))
    return limits


def effective_limit(cfg, limits, credential):
    limit = capacities(cfg)[1]
    return min(
        limit,
        limits.get(("pool", cfg.get("pool")), limit),
        limits.get(("credential", credential), limit),
    )


def reserve(db, row, method, client):
    if row["calls"] >= row["snapshot"]["calls"]:
        raise ModelError("本次调用预算已用尽")
    cfg = db.execute(
        "SELECT config FROM hosts WHERE id=%s FOR SHARE", (row["host_id"],)
    ).fetchone()["config"]
    pool = cfg.get("pool") or "@" + cfg["reference"]
    credential = identity(client, cfg)
    limit, _ = capacities(cfg)
    aliases = {}
    limits = pool_limits(
        (h["config"] for h in db.execute("SELECT config FROM hosts")), aliases=aliases
    )
    credentials = list({credential} | aliases.get(credential, set()))
    pool_limit = effective_limit(cfg, limits, credential)
    # Only contenders for the same host or account take the same short locks.
    for key in sorted(["h:" + str(row["host_id"]), "p:" + pool, "c:" + credential]):
        db.execute("SELECT pg_advisory_xact_lock(70704,hashtext(%s))", (key,))
    busy = db.execute(
        """SELECT count(*) FILTER (WHERE host_id=%s) host,
        count(*) FILTER (WHERE pool=%s) pooled,count(*) FILTER(WHERE credential=ANY(%s)) same,
        min(pool_limit) FILTER (WHERE pool=%s) pool_cap,
        min(pool_limit) FILTER (WHERE credential=ANY(%s)) cred_cap
        FROM usage_records WHERE NOT stopped AND state IN ('reserved','sent','running','unknown')""",
        (row["host_id"], pool, credentials, pool, credentials),
    ).fetchone()
    if (
        busy["host"] >= limit
        or busy["pooled"] >= min(pool_limit, busy["pool_cap"] or pool_limit)
        or busy["same"] >= min(pool_limit, busy["cred_cap"] or pool_limit)
    ):
        return None
    return db.execute(
        """INSERT INTO usage_records(run_id,epoch,host_id,agent_id,runtime,operation,state,pool,pool_limit,credential)
        VALUES(%s,%s,%s,%s,%s,%s,'reserved',%s,%s,%s) RETURNING id""",
        (
            row["id"],
            row["epoch"],
            row["host_id"],
            row["agent_id"],
            cfg["runtime"],
            method,
            pool,
            pool_limit,
            credential,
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
                row["snapshot"]["host"]["runtime"],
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
