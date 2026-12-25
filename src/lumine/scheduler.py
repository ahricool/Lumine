"""Postgres is the authority. Only admission is serialized, never execution."""

import os
import time
from contextlib import contextmanager, nullcontext
from dataclasses import asdict, dataclass
from uuid import uuid4

from psycopg.types.json import Jsonb

from . import projects
from .calls import confirm, reconcile
from .inventory import readiness, resources
from .resources import scrub, visible
from .runtime import Model, build
from .store import ACTIVE, STATES, checkpoint, event, fetch

TTL = 15


class Lost(Exception):
    """The executor may no longer write or issue calls."""


@dataclass
class Assignment:
    row: dict
    task: dict
    runtime: object
    seconds: float


def release(db, row, state, reason):
    db.execute(
        """UPDATE task_runs SET state=%s,reason=%s,ended_at=clock_timestamp(),
        worker=NULL,expires=NULL WHERE id=%s""",
        (state, reason, row["id"]),
    )
    event(db, row, state, reason)
    if row.get("worker"):
        event(db, row, "release", "释放执行权和并发名额")


def finish_saved_direct(db, row):
    """A committed final answer wins over a later stop or loss of ownership."""
    if row["requirements"].get("mode") != "direct" or row["inflight"]:
        return False
    saved = db.execute(
        """INSERT INTO artifacts(run_id,content)
        SELECT %s, body->>'result' FROM tasks WHERE id=%s AND body->>'remaining'='0'
        AND length(body->>'result')>0 AND EXISTS (
            SELECT FROM usage_records WHERE run_id=%s AND operation='direct' AND state='committed'
        ) RETURNING run_id""",
        (row["id"], row["task_id"], row["id"]),
    ).fetchone()
    if saved:
        release(db, row, "completed", "直接执行结果已保存")
    return bool(saved)


def authorize(db, user, task):
    if not user or not user["enabled"]:
        raise PermissionError
    if task.get("directory_id"):
        projects.verify(db, user["id"], task)
    # Legacy create/run implicitly selects the default Agent. Enforce both grants.
    if not task.get("strategy") and not task.get("agent_id"):
        key = db.execute("SELECT default_agent FROM scheduler_settings").fetchone()[
            "default_agent"
        ]
        task = {**task, "agent_id": key}

    for field, table in (("host_id", "hosts"), ("agent_id", "agents")):
        if key := task.get(field):
            item = db.execute(f"SELECT * FROM {table} WHERE id=%s", (key,)).fetchone()
            if not item or not visible(item["config"], user):
                raise PermissionError
            if table == "agents":
                if task.get("host_id") and task["host_id"] != item["host_id"]:
                    raise ValueError("Agent 不属于所选主机")
                host = db.execute(
                    "SELECT config FROM hosts WHERE id=%s", (item["host_id"],)
                ).fetchone()
                if not visible(host["config"], user):
                    raise PermissionError
    if (
        task.get("workspace_id")
        and not db.execute(
            """SELECT 1 FROM workspaces w JOIN projects p ON p.id=w.project_id
        WHERE w.id=%s AND p.owner_id=%s""",
            (task["workspace_id"], user["id"]),
        ).fetchone()
    ):
        raise PermissionError


class Scheduler:
    def __init__(self, runner):
        self.runner = runner
        self.store = runner.store
        self.worker = uuid4().hex
        self.maintenance_at = 0
        self.more = False
        self.retention = max(0, int(os.getenv("LUMINE_EVENT_RETENTION_DAYS") or 0))

    def enqueue(
        self,
        key,
        uid,
        rounds,
        action="run",
        expected=None,
        call_ids=None,
        *,
        connection=None,
    ):
        with (
            self.store.session()
            if connection is None
            else nullcontext(connection) as db
        ):
            db.execute(
                "SELECT id FROM task_runs WHERE task_id=%s AND owner_id=%s ORDER BY id DESC LIMIT 1 FOR UPDATE",
                (key, uid),
            )
            task = fetch(db, key, uid, True)
            if task["state"] in (*ACTIVE, "queued"):
                raise ValueError("任务已在执行或排队")
            state = task["state"]
            if task.get("abandoned"):
                raise ValueError("已明确放弃，不可再次执行")
            pending = task.get("unresolved")
            confirm(db, task, action, expected, call_ids)
            if action == "abandon":
                db.execute(
                    "UPDATE task_runs SET state='cancelled',reason='已人工核对并放弃任务' WHERE id=%s",
                    (expected,),
                )
                if task.get("session_id"):
                    original = db.execute(
                        "SELECT * FROM task_runs WHERE id=%s", (expected,)
                    ).fetchone()
                    event(db, original, "cancelled", "已人工核对并放弃任务")
                return fetch(db, key, uid)
            if sid := task.get("session_id"):
                db.execute(
                    "SELECT id FROM chat_sessions WHERE id=%s FOR NO KEY UPDATE", (sid,)
                )
                if state == "completed":
                    raise ValueError("本轮已完成，请在原会话中追问或新建探索")
                if (
                    task["mode"] == "direct"
                    and db.execute(
                        """SELECT FROM chat_messages
                    WHERE session_id=%s AND role='assistant' AND id>(
                      SELECT id FROM chat_messages WHERE task_id=%s AND role='assistant')""",
                        (sid, key),
                    ).fetchone()
                    is not None
                ):
                    raise ValueError("已有后续对话，请重新提问")
                if task["mode"] == "rsi":
                    rounds = task.get("remaining") or task["session_rounds"]
            allowed = {
                "run": (
                    "pending",
                    "completed",
                    "paused",
                    "failed",
                    "timeout",
                    "cancelled",
                ),
                "retry": ("failed", "timeout", "cancelled"),
                "resume": ("paused",),
                "confirm": (
                    "waiting",
                    "interrupted",
                    "timeout",
                    "cancelled",
                    "paused",
                    "failed",
                )
                if pending
                else ("waiting", "interrupted"),
            }
            if state not in allowed.get(action, ()) or (
                expected is not None and task.get("run_id") != expected
            ):
                raise ValueError("任务状态已变化，请刷新")
            if reason := self.runner.incompatibility(task):
                raise ValueError(reason)
            user = db.execute(
                "SELECT id,role,enabled FROM users WHERE id=%s", (uid,)
            ).fetchone()
            if task.get("mode") == "rsi" and task.get("directory_id"):
                task["project_write"] = True
            authorize(db, user, task)
            attempt = db.execute(
                "SELECT coalesce(max(attempt),0)+1 n FROM task_runs WHERE task_id=%s",
                (key,),
            ).fetchone()["n"]
            req = {
                k: task.get(k)
                for k in (
                    "host_id",
                    "agent_id",
                    "workspace_id",
                    "strategy",
                    "tags",
                    "runtime",
                    "model_filter",
                    "seconds",
                    "call_limit",
                    "mode",
                )
            }
            if task.get("directory_id"):
                req.update(
                    {
                        k: task.get(k)
                        for k in (
                            "session_id",
                            "directory_id",
                            "directory_identity",
                            "project_write",
                        )
                    }
                )
            if not task.get("strategy"):
                req["agent_id"] = db.execute(
                    "SELECT default_agent FROM scheduler_settings"
                ).fetchone()["default_agent"]
            if action == "resume" or action == "confirm":
                rounds = task.get("remaining") or rounds
            task.update(
                status=STATES["queued"], remaining=rounds, error=None, stage="等待调度"
            )
            task.pop("result", None)
            checkpoint(db, task)
            row = db.execute(
                """INSERT INTO task_runs(task_id,owner_id,priority,requirements,state,attempt)
                VALUES(%s,%s,%s,%s,'queued',%s) RETURNING *""",
                (key, uid, task.get("priority", 0), Jsonb(req), attempt),
            ).fetchone()
            if state != "pending":
                event(
                    db,
                    row,
                    action,
                    {
                        "confirm": "用户已确认允许再次调用",
                        "resume": "继续执行",
                        "retry": "重试执行",
                    }.get(action, "再次运行"),
                )
            event(db, row, "queued", "进入执行队列")
            return fetch(db, key, uid)

    def control(self, key, uid, action, expected=None):
        with self.store.session() as db:
            db.execute("SELECT pg_advisory_xact_lock(70701)")
            # Use the same lock order as checkpoint and finish: run before task.
            row = db.execute(
                """SELECT * FROM task_runs WHERE task_id=%s AND owner_id=%s
                ORDER BY id DESC LIMIT 1 FOR UPDATE""",
                (key, uid),
            ).fetchone()
            task = fetch(db, key, uid, True)
            if (row and row["id"] != task.get("run_id")) or (
                not row and task.get("run_id")
            ):
                raise ValueError("任务状态已变化")
            if expected is not None and task.get("run_id") != expected:
                raise ValueError("执行记录已变化")
            state = task["state"]
            pause = action == "pause"
            if state in ("assigned", "starting", "running") or (
                not pause and state == "pausing"
            ):
                target = "pausing" if pause else "cancelling"
                db.execute(
                    "UPDATE task_runs SET state=%s,reason=%s WHERE id=%s",
                    (target, STATES[target], row["id"]),
                )
                event(db, row, target, STATES[target])
            elif state == "queued" or (
                row and not pause and state in ("paused", "waiting", "interrupted")
            ):
                target = "paused" if pause else "cancelled"
                release(
                    db,
                    row,
                    target,
                    "已停止排队，外部调用仍待核对"
                    if task.get("unresolved")
                    else STATES[target],
                )
            elif (
                not pause and not row and state in ("pending", "paused", "interrupted")
            ):
                task.update(status="已取消", stage="已取消")
                checkpoint(db, task)
                event(db, {"task_id": key, "owner_id": uid}, "cancelled", "已取消")
            else:
                raise ValueError("当前状态不允许该操作")
            return fetch(db, key, uid)

    def recover(self, db):
        for (
            row
        ) in db.execute("""SELECT * FROM task_runs WHERE expires<=clock_timestamp()
              ORDER BY id LIMIT 32 FOR UPDATE SKIP LOCKED""").fetchall():
            state = row["state"]
            if reconcile(db, row):
                release(db, row, "waiting", "执行权过期，调用结果未知，核对后方可重试")
            elif finish_saved_direct(db, row):
                continue
            elif state in ("pausing", "cancelling"):
                target = "paused" if state == "pausing" else "cancelled"
                release(db, row, target, STATES[target])
            elif db.execute(
                "SELECT clock_timestamp()>=%s expired", (row["deadline"],)
            ).fetchone()["expired"]:
                release(db, row, "timeout", "任务执行超时")
            else:
                event(db, row, "interrupted", "租约过期，保留检查点")
                event(db, row, "release", "已回收过期名额")
                db.execute(
                    """UPDATE task_runs SET state='queued',reason='',worker=NULL,
                    expires=NULL WHERE id=%s""",
                    (row["id"],),
                )
                event(db, row, "queued", "从安全检查点重新排队")

    def choose(self, db, row, hosts, agents, settings):
        req = row["requirements"]
        if req.get("directory_id"):
            try:
                projects.verify(db, row["owner_id"], req, admission=True)
            except PermissionError:
                return None, "项目目录或 Agent 授权已撤销，请联系管理员"
            except ValueError as exc:
                return None, str(exc)
        options = []
        reasons = []
        preferred = None
        if req["workspace_id"]:
            space = db.execute(
                """SELECT w.* FROM workspaces w JOIN projects p ON w.project_id=p.id
                WHERE w.id=%s AND p.owner_id=%s""",
                (req["workspace_id"], row["owner_id"]),
            ).fetchone()
            if not space:
                return None, "工作空间无权访问"
            preferred = space["host_id"]
        user = {"id": row["owner_id"], "role": row["role"]}
        strategy = req["strategy"] or settings["strategy"]
        task = None
        for a in agents:
            h = hosts[a["host_id"]]
            cfg, spec = h["config"], a["config"]
            if (req["host_id"] and h["id"] != req["host_id"]) or (
                req["agent_id"] and a["id"] != req["agent_id"]
            ):
                continue
            if not visible(cfg, user) or not visible(spec, user):
                continue
            engine = spec.get("engine", cfg["runtime"])
            if (
                not req["runtime"]
                and not req["agent_id"]
                and engine in ("agy", "claude")
            ):
                # Never redirect automatic Codex jobs to a different provider.
                continue
            if req["runtime"] and req["runtime"] != engine:
                reasons.append("Runtime 不匹配")
                continue
            if not set(req["tags"] or []).issubset(cfg["tags"] + spec["tags"]):
                reasons.append("标签不匹配")
                continue
            if a["used"] >= spec["capacity"] or h["used"] >= cfg["capacity"]:
                reasons.append("主机或 Agent 并发已满")
                continue
            native_rsi = req.get("mode") == "rsi" and cfg["transport"] == "worker"
            if native_rsi and spec["model"]:
                # The CLI resolves its own model. A legacy override was never sent.
                # Use the effective config for matching, signatures and snapshots.
                spec = dict(spec, model="")
                a = dict(a, config=spec)
            runtime = build(self.runner.agent, cfg, spec)
            if req["model_filter"] and req["model_filter"] != runtime.client.name:
                reasons.append("模型不匹配")
                continue
            reason = readiness(
                h,
                spec,
                runtime,
                project=bool(req.get("directory_id")),
                mode=req.get("mode"),
            )
            if reason:
                reasons.append(reason)
                continue
            if (
                native_rsi
                and not db.execute(
                    """SELECT 1 FROM worker_links WHERE host_id=%s AND split_part(version,'.',2)::int>=6""",
                    (h["id"],),
                ).fetchone()
            ):
                reasons.append("原生 RSI 需要管理员更新 Worker 至 2.6.0 或更高版本")
                continue
            if task is None:
                task = fetch(db, row["task_id"])
            if "codex_provider" in task and runtime.client.provider != "codex":
                reasons.append("历史使用的模型提供商不兼容")
                continue
            signature = self.runner.signature(runtime.client, spec, task)
            if not task.get("strategy") and (
                cfg["reference"] != "ENV"
                or signature != self.runner.signature(task=task)
            ):
                reasons.append("旧任务需要相同的默认模型与提示配置")
                continue
            if (
                row["binding"] and row["binding"] != signature
            ) or not self.runner.compatible(task):
                reasons.append("任务、工作空间、模型或评估版本不兼容")
                continue
            key = (
                strategy == "workspace" and preferred != h["id"],
                a["id"] <= settings["cursor_id"]
                if strategy == "round"
                else h["used"] / cfg["capacity"],
                0 if strategy == "round" else a["used"] / spec["capacity"],
                a["id"],
            )
            options.append((key, h, a, runtime, task, signature))
        if not options:
            return None, "、".join(dict.fromkeys(reasons)) or "没有匹配且已授权的资源"
        choice = min(options, key=lambda o: o[0])
        _, h, a, *_ = choice
        why = {"load": "最低负载", "round": "轮询", "workspace": "工作区优先"}[strategy]
        if req["agent_id"] or req["host_id"]:
            why = "指定资源 · " + why
        return (
            choice,
            f"{why} · {h['config']['name']} {h['used']}/{h['config']['capacity']} · {a['config']['name']} {a['used']}/{a['config']['capacity']}",
        )

    def claim(self):
        self.more = False
        with self.store.session() as db:
            if not db.execute("SELECT pg_try_advisory_xact_lock(70701) ok").fetchone()[
                "ok"
            ]:
                return
            self.recover(db)
            if time.monotonic() >= self.maintenance_at:
                self.maintenance_at = time.monotonic() + 15
                db.execute(
                    """DELETE FROM worker_links WHERE heartbeat<now()-interval '30 seconds'"""
                )
                db.execute("""DELETE FROM worker_requests q WHERE created_at<now()-interval '5 minutes'
                    AND NOT EXISTS(SELECT 1 FROM task_runs r WHERE r.id=q.run_id AND r.epoch=q.epoch AND r.worker IS NOT NULL)""")
                if self.retention:
                    db.execute(
                        """DELETE FROM run_events WHERE id IN
                    (SELECT e.id FROM run_events e JOIN task_runs r ON e.run_id=r.id
                     WHERE r.ended_at<now()-make_interval(days=>%s) AND r.state IN ('completed','cancelled','failed','timeout')
                     AND e.kind IN ('call','output','model','connect','checkpoint','capacity')
                     ORDER BY e.id LIMIT 500)""",
                        (self.retention,),
                    )
            settings = db.execute("SELECT * FROM scheduler_settings").fetchone()
            busy = db.execute(
                "SELECT count(*)+(SELECT count(*) FROM native_permits) n FROM task_runs WHERE worker IS NOT NULL"
            ).fetchone()["n"]
            pending = db.execute("""WITH candidates AS MATERIALIZED (
                SELECT candidate.id,u.role,u.enabled,u.quota,u.dispatched,candidate.priority
                FROM users u CROSS JOIN LATERAL (
                    SELECT id,priority,row_number() OVER (ORDER BY priority DESC,id) pos FROM task_runs
                    WHERE owner_id=u.id AND state='queued' AND next_check<=now()
                    ORDER BY priority DESC,id LIMIT 32
                ) candidate ORDER BY candidate.pos,u.dispatched NULLS FIRST,candidate.priority DESC,candidate.id LIMIT 32
            )
            SELECT r.*,c.role,c.enabled,c.quota,t.binding,
                EXISTS(SELECT 1 FROM usage_records u WHERE u.run_id=r.id AND u.state='unknown') unresolved,
                (SELECT count(*) FROM task_runs b WHERE b.owner_id=r.owner_id AND worker IS NOT NULL) + (SELECT count(*) FROM native_permits WHERE owner_id=r.owner_id) used
                FROM candidates c JOIN task_runs r ON r.id=c.id JOIN tasks t ON t.id=r.task_id
                WHERE r.state='queued' ORDER BY c.dispatched NULLS FIRST,c.priority DESC,r.id
                FOR UPDATE OF r SKIP LOCKED""").fetchall()
            if not pending:
                return
            hosts, agents = resources(db) if busy < settings["capacity"] else ({}, [])
            for row in pending:
                # Older queues may already contain an attempt with unverified delivery.
                if (row["unresolved"] or row["inflight"]) and reconcile(db, row):
                    release(
                        db,
                        row,
                        "waiting",
                        "旧运行有未确认的外部调用，请先核对结果与费用",
                    )
                    continue
                if (
                    row["deadline"]
                    and db.execute(
                        "SELECT clock_timestamp()>=%s expired", (row["deadline"],)
                    ).fetchone()["expired"]
                ):
                    release(db, row, "timeout", "恢复前已达到时间预算")
                    continue
                choice = None
                if not row["enabled"]:
                    reason = "账号已停用"
                elif busy >= settings["capacity"]:
                    reason = "系统并发已满"
                elif row["used"] >= row["quota"]:
                    reason = "用户并发配额已满"
                else:
                    choice, reason = self.choose(db, row, hosts, agents, settings)
                if not choice:
                    # Defer an obstructed full page so lower compatible work cannot starve.
                    defer = len(pending) == 32 and busy < settings["capacity"]
                    if reason != row["reason"] or defer:
                        db.execute(
                            """UPDATE task_runs SET reason=%s,
                            next_check=CASE WHEN %s THEN now()+interval '2 seconds' ELSE 'epoch'::timestamptz END
                            WHERE id=%s""",
                            (reason, defer, row["id"]),
                        )
                        if reason != row["reason"]:
                            event(db, row, "queue", reason)
                    continue
                _, h, a, runtime, task, signature = choice
                req = row["requirements"]
                spec = a["config"]
                seconds = min(req["seconds"] or 86400, spec["seconds"])
                snapshot = {
                    "host": h["config"],
                    "agent": spec,
                    "workspace_id": req["workspace_id"],
                    "model": runtime.client.name,
                    "version": (
                        h["health"].get("engines", {}).get(spec["engine"])
                        if spec.get("engine") in ("agy", "claude")
                        else h["health"].get("version")
                    ),
                    "signature": signature,
                    "seconds": seconds,
                    "calls": min(spec["calls"], req["call_limit"] or 10000),
                }
                snapshot["model_config"] = asdict(
                    Model.configured(runtime.client, spec)
                )
                snapshot = scrub(snapshot)
                if previous := row["snapshot"]:
                    snapshot["calls"] = min(previous["calls"], snapshot["calls"])
                    seconds = snapshot["seconds"] = min(previous["seconds"], seconds)
                row = db.execute(
                    """UPDATE task_runs SET worker=%s,epoch=epoch+1,
                    expires=clock_timestamp()+make_interval(secs=>%s),
                    deadline=least(deadline,coalesce(started_at,clock_timestamp())+make_interval(secs=>%s)),
                    started_at=coalesce(started_at,clock_timestamp()),host_id=%s,agent_id=%s,
                    snapshot=%s,state='assigned',reason='',dispatch_reason=%s WHERE id=%s
                    RETURNING *,extract(epoch from deadline-clock_timestamp()) remaining_time""",
                    (
                        self.worker,
                        TTL,
                        seconds,
                        h["id"],
                        a["id"],
                        Jsonb(snapshot),
                        reason,
                        row["id"],
                    ),
                ).fetchone()
                db.execute(
                    """INSERT INTO run_allocations(run_id,epoch,host_id,agent_id,snapshot,executor)
                    VALUES(%s,%s,%s,%s,%s,%s)""",
                    (
                        row["id"],
                        row["epoch"],
                        h["id"],
                        a["id"],
                        Jsonb(snapshot),
                        self.worker,
                    ),
                )
                db.execute(
                    "UPDATE users SET dispatched=clock_timestamp() WHERE id=%s",
                    (row["owner_id"],),
                )
                db.execute("UPDATE scheduler_settings SET cursor_id=%s", (a["id"],))
                db.execute(
                    "UPDATE tasks SET binding=%s WHERE id=%s",
                    (signature, row["task_id"]),
                )
                if req["workspace_id"]:
                    db.execute(
                        "UPDATE workspaces SET host_id=%s WHERE id=%s",
                        (h["id"], req["workspace_id"]),
                    )
                event(db, row, "assigned", reason)
                event(db, row, "lease", f"获取执行权 · 版本 {row['epoch']}")
                task.update(state="assigned", status="已分配", stage=reason)
                if hasattr(runtime.client, "ssh"):
                    runtime.client.ssh.timeout = seconds
                runtime.client.timeout = seconds
                if h["config"]["transport"] == "worker":
                    runtime.client.ssh.store = self.store
                    runtime.client.ssh.lease = row
                return Assignment(row, task, runtime, float(row["remaining_time"]))
            self.more = len(pending) == 32 and busy < settings["capacity"]

    @contextmanager
    def fenced(self, lease):
        with self.store.session() as db:
            current = db.execute(
                """WITH locked AS MATERIALIZED (
                SELECT * FROM task_runs WHERE id=%s AND epoch=%s AND worker=%s FOR UPDATE
                ) SELECT *,clock_timestamp()>=deadline overdue FROM locked WHERE expires>clock_timestamp()""",
                (lease["id"], lease["epoch"], self.worker),
            ).fetchone()
            if not current:
                raise Lost
            yield db, current

    def pulse(self, lease):
        with self.fenced(lease) as (db, row):
            db.execute(
                "UPDATE task_runs SET expires=clock_timestamp()+make_interval(secs=>%s) WHERE id=%s",
                (TTL, row["id"]),
            )
            if row["state"] != "running":
                return row["state"]
            host = db.execute(
                "SELECT health,checked_at<now()-interval '20 seconds' stale FROM hosts WHERE id=%s",
                (row["host_id"],),
            ).fetchone()
            if host["health"].get("online") is False or (
                row["snapshot"]["host"]["transport"] == "worker" and host["stale"]
            ):
                return "offline"
            return "running"

    def begin(self, lease):
        with self.fenced(lease) as (db, row):
            if row["state"] != "assigned":
                return False
            db.execute(
                "UPDATE task_runs SET state='starting' WHERE id=%s", (row["id"],)
            )
            event(
                db,
                row,
                "starting",
                "启动 "
                + row["snapshot"]["agent"].get(
                    "engine", row["snapshot"]["host"]["runtime"]
                ),
            )
        with self.fenced(lease) as (db, row):
            if row["state"] != "starting":
                return False
            db.execute("UPDATE task_runs SET state='running' WHERE id=%s", (row["id"],))
            event(db, row, "running", "开始执行")
            return True

    def finish(self, lease, state, reason, task=None):
        with self.fenced(lease) as (db, row):
            if row["state"] in ("pausing", "cancelling"):
                state = "paused" if row["state"] == "pausing" else "cancelled"
                reason = STATES[state]
            elif row["overdue"]:
                state, reason = "timeout", "任务执行超时"
            if reconcile(db, row):
                if state != "timeout":
                    state = "waiting"
                reason = "存在未确认的外部调用，请先核对结果与费用"
            elif state != "completed" and finish_saved_direct(db, row):
                return
            if state == "completed":
                result = task.get("result") or (
                    (task["history"][-1].get("best") or {}).get("answer")
                    if task["history"]
                    else None
                )
                if result:
                    db.execute(
                        "INSERT INTO artifacts(run_id,content) VALUES(%s,%s)",
                        (row["id"], result),
                    )
                checkpoint(db, task)
            if state == "interrupted" and not row["inflight"]:
                # Graceful shutdown with a durable checkpoint and no outstanding call.
                db.execute(
                    "UPDATE task_runs SET expires=clock_timestamp() WHERE id=%s",
                    (row["id"],),
                )
                return
            release(db, row, state, reason)
