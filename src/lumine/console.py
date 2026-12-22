"""Authenticated inventory, configuration and read models for the console."""

import asyncio
import json
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from . import provision
from .auth import User, current_user
from .calls import capacities, configured_identity, effective_limit, pool_limits
from .inventory import readiness, resources
from .resources import AgentSpec, Name, Strategy, scrub, visible
from .runtime import build
from .signals import notify
from .store import STATES

router = APIRouter(prefix="/api")


def admin(user: User):
    if user["role"] != "admin":
        raise HTTPException(403, "仅管理员可操作")
    return user


Admin = Annotated[dict, Depends(admin)]


def audit(db, user, action, target=None, details=None):
    notify(db, "queue")
    db.execute(
        "INSERT INTO audit_logs(actor,action,target,details) VALUES(%s,%s,%s,%s)",
        (user["uid"], action, target, Jsonb(details or {})),
    )


def guard_admin(db, user):
    db.execute("select pg_advisory_xact_lock(70701)")
    if not db.execute(
        "SELECT 1 FROM users WHERE id=%s AND enabled AND role='admin'", (user["uid"],)
    ).fetchone():
        raise PermissionError


class AccountSettings(BaseModel):
    enabled: bool
    quota: int = Field(ge=0, le=500)
    role: Literal["admin", "user"]


@router.get("/users")
def accounts(request: Request, user: Admin, before: int | None = None):
    with request.app.state.store.session() as db:
        users = db.execute("""SELECT u.id,u.username,u.email,u.enabled,u.role,u.quota,
            count(r.id) FILTER(WHERE r.worker IS NOT NULL) running,coalesce(sum(r.calls),0) calls,
            (SELECT count(*) FROM usage_records c JOIN task_runs t ON t.id=c.run_id
                WHERE t.owner_id=u.id AND c.state IN ('sent','running')) active
            FROM users u LEFT JOIN task_runs r ON u.id=r.owner_id GROUP BY u.id ORDER BY u.id""").fetchall()
        logs = db.execute(
            """SELECT * FROM audit_logs WHERE id<%s AND action NOT LIKE 'calls.%%'
                   ORDER BY id DESC LIMIT 50""",
            (before or 2**63 - 1,),
        ).fetchall()
        return scrub({"users": users, "audit": logs})


@router.post("/users/{key}")
def configure_user(key: int, request: Request, user: Admin, body: AccountSettings):
    with request.app.state.store.session() as db:
        guard_admin(db, user)
        old = db.execute(
            "SELECT enabled,quota,role FROM users WHERE id=%s FOR UPDATE", (key,)
        ).fetchone()
        if not old:
            raise HTTPException(404, "用户不存在")
        if key == user["uid"] and (not body.enabled or body.role != "admin"):
            raise ValueError("不可停用或降级当前管理员")
        invalidate = old["enabled"] != body.enabled or old["role"] != body.role
        db.execute(
            "UPDATE users SET enabled=%s,quota=%s,role=%s,session_version=session_version+%s WHERE id=%s",
            (body.enabled, body.quota, body.role, int(invalidate), key),
        )
        audit(
            db, user, "users.update", key, {"before": old, "after": body.model_dump()}
        )
        return {"ok": True}


def grants(cfg):
    return {
        k: cfg.get(k)
        for k in (
            "name",
            "users",
            "shared",
            "enabled",
            "archived",
            "capacity",
            "host_id",
            "call_capacity",
            "pool_capacity",
            "pool",
            "maintenance",
            "accepting",
        )
        if k in cfg
    }


class Grant(BaseModel):
    resource: Literal["hosts", "agents"]
    key: int
    allowed: bool


@router.post("/users/{uid}/access")
def grant(request: Request, user: Admin, uid: int, body: Grant):
    with request.app.state.store.session() as db:
        guard_admin(db, user)
        if not db.execute(
            "SELECT 1 FROM users WHERE id=%s AND role='user'", (uid,)
        ).fetchone():
            raise ValueError("请先选择普通用户")
        row = db.execute(
            f"SELECT config FROM {body.resource} WHERE id=%s FOR UPDATE", (body.key,)
        ).fetchone()
        if not row or row["config"]["archived"] or row["config"]["shared"]:
            raise ValueError("请先在资源编辑中解除共享或恢复资源")
        cfg = row["config"]
        before = grants(cfg)
        entries = set(cfg["users"])
        if body.allowed:
            entries.add(uid)
        else:
            entries.discard(uid)
        cfg["users"] = sorted(entries)
        db.execute(
            f"UPDATE {body.resource} SET config=%s,updated_at=clock_timestamp() WHERE id=%s",
            (Jsonb(cfg), body.key),
        )
        audit(
            db,
            user,
            body.resource + ".grant",
            body.key,
            {"before": before, "after": grants(cfg), "user": uid},
        )
    return {"ok": True}


def configure(request, user, table, body, key):
    cfg = body.model_dump()
    if scrub(cfg) != cfg:
        raise ValueError("请使用服务端凭据引用，勿填写敏感信息")
    with request.app.state.store.session() as db:
        guard_admin(db, user)
        if body.users and db.execute(
            "SELECT count(*) n FROM users WHERE id=ANY(%s)", (body.users,)
        ).fetchone()["n"] != len(body.users):
            raise ValueError("授权用户不存在或重复")
        old = None
        if key:
            old = db.execute(
                f"SELECT * FROM {table} WHERE id=%s FOR UPDATE", (key,)
            ).fetchone()
            if not old:
                raise HTTPException(404, "资源不存在")
        if table == "hosts":
            if (body.runtime == "api") != (body.transport == "http"):
                raise ValueError("Runtime 与连接方式不匹配")
            if (
                body.reference == "ENV"
                and (
                    body.transport == "ssh"
                    or request.app.state.runner.agent.provider == "codex"
                )
                and (body.enabled or not body.archived)
            ):
                raise ValueError("默认 SSH 执行已停用，请手动新增 Worker")
            if body.transport == "ssh" and not body.address:
                raise ValueError("请填写 SSH 地址")
            if (
                body.reference == "ENV" or (old and old["config"]["reference"] == "ENV")
            ) and (
                not old
                or any(
                    old["config"][k] != cfg[k]
                    for k in ("runtime", "transport", "address", "port", "reference")
                )
            ):
                raise ValueError("默认连接参数由 .env 管理")
            if db.execute(
                "SELECT 1 FROM hosts WHERE config->>'reference'=%s AND id<>%s",
                (body.reference, key or 0),
            ).fetchone():
                raise ValueError("每台主机需要独立的凭据引用")
            if old:
                if (
                    old["config"].get("pool", "") != cfg["pool"]
                    and db.execute(
                        "SELECT 1 FROM usage_records WHERE host_id=%s AND NOT stopped AND state IN ('sent','running','reserved','unknown')",
                        (key,),
                    ).fetchone()
                ):
                    raise ValueError("请等待在途调用结束并核对未知结果，再调整账号池")
                changed = any(
                    old["config"][k] != cfg[k]
                    for k in ("runtime", "transport", "address", "port", "reference")
                )
                if (
                    changed
                    and db.execute(
                        "SELECT 1 FROM task_runs WHERE host_id=%s AND worker IS NOT NULL",
                        (key,),
                    ).fetchone()
                ):
                    raise ValueError("请先停止接单并等待运行结束")
                if (
                    changed
                    and db.execute(
                        "SELECT 1 FROM work_directories WHERE host_id=%s", (key,)
                    ).fetchone()
                ):
                    raise ValueError("本机已登记项目，请为其他执行机新建主机")
                if changed or body.archived or not body.enabled:
                    db.execute("DELETE FROM worker_links WHERE host_id=%s", (key,))
                    db.execute(
                        "UPDATE hosts SET health='{}',checked_at=NULL WHERE id=%s",
                        (key,),
                    )
                db.execute(
                    "UPDATE hosts SET config=%s,updated_at=clock_timestamp(),probe_after=now() WHERE id=%s",
                    (Jsonb(cfg), key),
                )
            else:
                key = db.execute(
                    "INSERT INTO hosts(config) VALUES(%s) RETURNING id", (Jsonb(cfg),)
                ).fetchone()["id"]
            provision.configure(db, key, body, old)
        else:
            host = db.execute(
                "SELECT config FROM hosts WHERE id=%s", (body.host_id,)
            ).fetchone()
            if not host or host["config"]["archived"]:
                raise ValueError("主机不存在或已归档")
            if (
                old
                and old["host_id"] != body.host_id
                and db.execute(
                    "SELECT 1 FROM directory_agents WHERE agent_id=%s UNION ALL SELECT 1 FROM chat_sessions WHERE agent_id=%s",
                    (key, key),
                ).fetchone()
            ):
                raise ValueError("已绑定目录或会话的 Agent 不能迁移，请新建 Agent")
            if body.permission != "text" or body.tools:
                raise ValueError("请在工作目录中单独授权项目工具，普通任务仅支持文本")
            if body.directory and (
                host["config"]["runtime"] == "api" or ".." in body.directory.split("/")
            ):
                raise ValueError("请检查临时工作目录")
            if old:
                db.execute(
                    "UPDATE agents SET host_id=%s,config=%s,updated_at=clock_timestamp() WHERE id=%s",
                    (body.host_id, Jsonb(cfg), key),
                )
            else:
                key = db.execute(
                    "INSERT INTO agents(host_id,config) VALUES(%s,%s) RETURNING id",
                    (body.host_id, Jsonb(cfg)),
                ).fetchone()["id"]
            db.execute(
                "UPDATE hosts SET probe_after=now() WHERE id=%s", (body.host_id,)
            )
        audit(
            db,
            user,
            table + (".archive" if body.archived else ".update" if old else ".create"),
            key,
            {"before": grants(old["config"]) if old else {}, "after": grants(cfg)},
        )
    return {"id": key}


@router.post("/hosts")
def host(
    request: Request, user: Admin, body: provision.HostInput, key: int | None = None
):
    return configure(request, user, "hosts", body, key)


@router.post("/hosts/ssh-key")
async def ssh_key(user: Admin, body: provision.Target):
    return await provision.inspect_key(body)


class DeployRequest(BaseModel):
    target: str


@router.post("/hosts/{key}/deploy", status_code=202)
def deploy_worker(request: Request, user: Admin, key: int, body: DeployRequest):
    with request.app.state.store.session() as db:
        guard_admin(db, user)
        provision.enqueue(db, key, body.target)
        audit(db, user, "hosts.deploy", key, {"target": body.target})
    return {"ok": True}


@router.post("/agents")
def agent(request: Request, user: Admin, body: AgentSpec, key: int | None = None):
    return configure(request, user, "agents", body, key)


@router.post("/hosts/{key}/probe")
async def probe(request: Request, user: Admin, key: int):
    inv = request.app.state.runner.inventory

    def reserve():
        with inv.store.session() as db:
            h = db.execute(
                """SELECT config,health,checked_at>now()-interval '20 seconds' fresh
                FROM hosts WHERE id=%s""",
                (key,),
            ).fetchone()
            if not h:
                raise HTTPException(404, "主机不存在")
            audit(db, user, "hosts.probe", key)
        return h

    h = await asyncio.to_thread(reserve)
    if h["config"]["transport"] == "worker":
        from .bridge import WorkerChannel

        return await WorkerChannel(inv.store, None, host=key).probe([])
    rows = await asyncio.to_thread(inv.reserve, key)
    if not rows:
        raise ValueError("无法连接已归档或正在更新的主机")
    return await inv.check(rows[0])


class Settings(BaseModel):
    strategy: Strategy
    capacity: int = Field(ge=1, le=500)
    quota: int = Field(ge=1, le=500)


@router.post("/settings")
def settings(request: Request, user: Admin, body: Settings):
    with request.app.state.store.session() as db:
        guard_admin(db, user)
        db.execute(
            "UPDATE scheduler_settings SET strategy=%s,capacity=%s",
            (body.strategy, body.capacity),
        )
        db.execute("UPDATE users SET quota=%s WHERE id=%s", (body.quota, user["uid"]))
        audit(db, user, "settings.update", details=body.model_dump())
    return {"ok": True}


class Space(BaseModel):
    project: Name
    name: Name


@router.post("/workspaces")
def space(request: Request, user: User, body: Space):
    with request.app.state.store.session() as db:
        p = db.execute(
            """INSERT INTO projects(owner_id,name) VALUES(%s,%s)
            ON CONFLICT(owner_id,name) DO UPDATE SET name=excluded.name RETURNING id""",
            (user["uid"], scrub(body.project)),
        ).fetchone()
        return db.execute(
            """INSERT INTO workspaces(project_id,name) VALUES(%s,%s)
            ON CONFLICT(project_id,name) DO UPDATE SET name=excluded.name RETURNING id""",
            (p["id"], scrub(body.name)),
        ).fetchone()


@router.get("/overview")
def overview(request: Request, user: User):
    uid = user["uid"]
    person = {"id": uid, "role": user["role"]}
    privileged = user["role"] == "admin"
    with request.app.state.store.session() as db:
        hosts, agents = resources(db)
        links = {
            r["host_id"]: r
            for r in db.execute("""SELECT host_id,heartbeat,protocol,version
          FROM worker_links WHERE heartbeat>now()-interval '20 seconds'""")
        }
        deployments = provision.overview(db) if privileged else {}
        limits = pool_limits(h["config"] for h in hosts.values())
        for h in hosts.values():
            h["deployment"] = deployments.get(h["id"])
            h["link"] = links.get(h["id"])
            h["call_limit"] = capacities(h["config"])[0]
            h["pool_limit"] = effective_limit(
                h["config"], limits, configured_identity(h["config"])
            )
            h["active"] = h["held"] = 0
        by_agent = {a["id"]: a for a in agents}
        for a in agents:
            a["active"] = 0
        for row in db.execute("""SELECT host_id,agent_id,
                count(*) FILTER(WHERE state IN ('sent','running')) active,
                count(*) FILTER(WHERE state='unknown') held
                FROM usage_records WHERE NOT stopped AND state IN ('reserved','sent','running','unknown')
                GROUP BY host_id,agent_id"""):
            if row["host_id"] in hosts:
                hosts[row["host_id"]]["active"] += row["active"]
                hosts[row["host_id"]]["held"] += row["held"]
            if row["agent_id"] in by_agent:
                by_agent[row["agent_id"]]["active"] += row["active"]
        prefs = db.execute(
            "SELECT strategy,capacity,quota FROM scheduler_settings,users WHERE users.id=%s",
            (uid,),
        ).fetchone()
        spaces = db.execute(
            """SELECT w.*,p.name project FROM workspaces w JOIN projects p ON p.id=w.project_id
            WHERE p.owner_id=%s ORDER BY w.id DESC""",
            (uid,),
        ).fetchall()
        counters = db.execute(
            """SELECT count(*) FILTER (WHERE worker IS NOT NULL) running,
            count(*) FILTER (WHERE state='queued') queued,
            count(*) FILTER (WHERE state='completed' AND ended_at>=date_trunc('day',now(),'Asia/Singapore')) completed,
            count(*) FILTER (WHERE state IN ('timeout','failed') AND ended_at>=date_trunc('day',now(),'Asia/Singapore')) failed,
            count(*) FILTER (WHERE state IN ('interrupted','waiting') AND NOT EXISTS
                (SELECT 1 FROM task_runs n WHERE n.task_id=r.task_id AND n.id>r.id)) waiting,
            coalesce(sum(calls),0) calls FROM task_runs r WHERE owner_id=%s""",
            (uid,),
        ).fetchone()
        counters.update(
            db.execute(
                """SELECT sum(tokens) tokens,sum(cost_usd) cost,
                count(*) FILTER (WHERE u.state IN ('sent','running')) active,
                count(*) FILTER (WHERE u.state='unknown') uncertain,
                count(*) FILTER (WHERE today AND (sent_at IS NOT NULL OR u.state='legacy')) today_calls,
                sum(tokens) FILTER(WHERE today) today_tokens,sum(cost_usd) FILTER(WHERE today) today_cost
                FROM (SELECT *,started_at>=date_trunc('day',now(),'Asia/Singapore') today FROM usage_records) u
                JOIN task_runs r ON r.id=u.run_id WHERE owner_id=%s""",
                (uid,),
            ).fetchone()
        )
        alerts = db.execute(
            """SELECT r.task_id,r.id,r.state,t.body->>'title' title,r.reason
           FROM task_runs r JOIN tasks t ON t.id=r.task_id WHERE r.owner_id=%s
           AND (r.state IN ('failed','timeout','waiting','interrupted') OR EXISTS
            (SELECT 1 FROM usage_records u WHERE u.run_id=r.id AND u.state='unknown'))
           AND NOT EXISTS(SELECT 1 FROM task_runs x WHERE x.task_id=r.task_id AND x.id>r.id)
           ORDER BY EXISTS (SELECT 1 FROM usage_records u WHERE u.run_id=r.id AND u.state='unknown') DESC,r.id DESC LIMIT 20""",
            (uid,),
        ).fetchall()
        stats = {
            r["agent_id"]: r
            for r in db.execute(
                """SELECT agent_id,sum(calls) calls,sum(tokens) tokens,
            count(*) FILTER (WHERE state='completed') completed,
            count(*) FILTER (WHERE state IN ('timeout','failed')) failed,
            (array_agg(state ORDER BY id DESC))[1] latest FROM task_runs r
            LEFT JOIN LATERAL (SELECT sum(tokens) tokens FROM usage_records WHERE run_id=r.id) u ON true
            WHERE owner_id=%s GROUP BY agent_id""",
                (uid,),
            )
        }
        running = db.execute(
            """SELECT task_id,agent_id,host_id,t.body->>'title' title FROM task_runs r JOIN tasks t ON r.task_id=t.id
            WHERE r.owner_id=%s AND worker IS NOT NULL""",
            (uid,),
        ).fetchall()
        events = db.execute(
            "SELECT * FROM run_events WHERE owner_id=%s ORDER BY id DESC LIMIT 12",
            (uid,),
        ).fetchall()
        logs = (
            db.execute(
                "SELECT * FROM audit_logs WHERE action NOT LIKE 'calls.%' ORDER BY id DESC LIMIT 25"
            ).fetchall()
            if privileged
            else []
        )
    allowed = []
    for a in agents:
        cfg = a["config"]
        h = hosts[a["host_id"]]
        if not visible(cfg, person) or not visible(h["config"], person):
            continue
        runtime = build(request.app.state.runner.agent, h["config"], cfg)
        reason = readiness(h, cfg, runtime)
        a["reason"] = reason
        a["stats"] = stats.get(a["id"], {})
        a["model"] = runtime.client.name
        a["available"] = (
            not reason
            and a["used"] < cfg["capacity"]
            and h["used"] < h["config"]["capacity"]
        )
        if not cfg["enabled"] or cfg["archived"]:
            status = "已停用"
        elif a["used"]:
            status = "运行中" if a["available"] else "繁忙"
        elif not h["fresh"] or not h["health"].get("online"):
            status = "离线"
        elif reason or not a["available"]:
            status = "等待中"
        else:
            status = {
                "paused": "已暂停",
                "failed": "异常",
                "timeout": "异常",
                "waiting": "等待中",
            }.get(a["stats"].get("latest"), "空闲")
        a["status"] = status
        if not privileged:
            a["config"] = {
                k: cfg[k]
                for k in (
                    "name",
                    "role",
                    "icon",
                    "tags",
                    "capacity",
                    "enabled",
                    "archived",
                    "description",
                    "revision",
                    "calls",
                )
            }
        allowed.append(a)
    public = []
    for h in hosts.values():
        cfg = h["config"]
        if not visible(cfg, person):
            continue
        h["online"] = bool(h["fresh"] and h["health"].get("online"))
        h["health"].pop("models", None)
        if not privileged:
            h["config"] = {
                k: cfg[k]
                for k in (
                    "name",
                    "tags",
                    "capacity",
                    "runtime",
                    "enabled",
                    "archived",
                    "description",
                    "transport",
                    "maintenance",
                    "accepting",
                )
            }
            h["health"].pop("directories", None)
        public.append(h)
    return scrub(
        {
            "alerts": alerts,
            "hosts": public,
            "agents": allowed,
            "settings": prefs,
            "spaces": spaces,
            "events": events,
            "stats": counters,
            "running": running,
            "logs": logs,
            "states": STATES,
        }
    )


def history(db, key, uid, before, limit, after=0):
    return db.execute(
        """SELECT id,task_id,run_id,kind,message,at FROM run_events
        WHERE owner_id=%s AND task_id=%s AND id<%s AND id>%s ORDER BY id DESC LIMIT %s""",
        (uid, key, before or 2**63 - 1, after, limit),
    ).fetchall()


@router.get("/tasks/{key}/runs")
def runs(
    request: Request,
    user: User,
    key: str,
    before: int | None = None,
    after: int = 0,
    limit: int = Query(25, ge=1, le=100),
):
    with request.app.state.store.session() as db:
        rows = db.execute(
            """SELECT r.id,r.task_id,r.host_id,r.agent_id,r.state,r.reason,r.snapshot,r.calls,r.epoch,r.dispatch_reason,r.attempt,
            r.created_at,r.started_at,r.ended_at,r.actual_model,a.content,
            (SELECT count(*) FROM run_events e WHERE e.task_id=r.task_id AND e.run_id<=r.id AND e.kind IN ('retry','confirm')
             AND e.message IN ('重试执行','用户已确认允许再次调用')) retries,
            (SELECT json_agg(to_jsonb(u)-'credential'-'pool' ORDER BY id) FROM usage_records u WHERE u.run_id=r.id) usage
            FROM task_runs r LEFT JOIN artifacts a ON a.run_id=r.id
            WHERE r.task_id=%s AND r.owner_id=%s AND r.id<%s AND r.id>%s ORDER BY r.id DESC LIMIT %s""",
            (key, user["uid"], before or 2**63 - 1, after, limit),
        ).fetchall()
        if not db.execute(
            "SELECT 1 FROM tasks WHERE id=%s AND owner_id=%s", (key, user["uid"])
        ).fetchone():
            raise HTTPException(404, "任务不存在")
        for r in rows:
            if snap := r["snapshot"]:
                for obj in (snap["host"], snap["agent"]):
                    for k in ("users", "reference", "address", "prompt", "directory"):
                        obj.pop(k, None)
        return scrub(rows)


@router.get("/tasks/{key}/events")
def events(
    request: Request,
    user: User,
    key: str,
    before: int | None = None,
    after: int = 0,
    limit: int = Query(50, ge=1, le=200),
):
    with request.app.state.store.session() as db:
        if not db.execute(
            "SELECT 1 FROM tasks WHERE id=%s AND owner_id=%s", (key, user["uid"])
        ).fetchone():
            raise HTTPException(404, "任务不存在")
        return history(db, key, user["uid"], before, limit, after)


@router.get("/stream")
async def stream(request: Request, user: User, uid: int, after: int = 0):
    if uid != user["uid"]:
        raise HTTPException(401)
    cursor = int(request.headers.get("last-event-id") or after)

    def read(position):
        with request.app.state.store.session() as db:
            return db.execute(
                "SELECT * FROM run_events WHERE owner_id=%s AND id>%s ORDER BY id LIMIT 100",
                (uid, position),
            ).fetchall()

    async def generate():
        nonlocal cursor
        next_check = 0
        signals = request.app.state.store.signals
        yield "retry: 1500\n\n"
        while not await request.is_disconnected():
            if asyncio.get_running_loop().time() >= next_check:
                next_check = asyncio.get_running_loop().time() + 8
                if not await asyncio.to_thread(current_user, request):
                    return
                yield ": connected\n\n"
            rows = await signals.page(uid, cursor, read)
            for row in rows:
                cursor = row["id"]
                yield f"id: {cursor}\ndata: {json.dumps(jsonable_encoder(row), ensure_ascii=False)}\n\n"
            if len(rows) < 100:
                await signals.wait(f"user:{uid}", 2)
                await asyncio.sleep(0.1)

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store"},
    )


@router.get("/agents/{key}/runs")
def agent_runs(
    request: Request,
    user: User,
    key: int,
    before: int | None = None,
    failed: bool = False,
):
    """Include prior failures even if a later retry ran elsewhere."""
    with request.app.state.store.session() as db:
        return scrub(
            db.execute(
                """SELECT r.id,r.task_id,t.body->>'title' title,
            r.state,r.reason,r.calls,r.actual_model,r.started_at,r.ended_at,
            r.snapshot->'host'->>'name' host,r.snapshot->'agent'->>'name' agent
            FROM task_runs r JOIN tasks t ON t.id=r.task_id
            WHERE r.owner_id=%s AND r.agent_id=%s AND r.id<%s
            AND (NOT %s OR r.state IN ('failed','timeout'))
            ORDER BY r.id DESC LIMIT 25""",
                (user["uid"], key, before or 2**63 - 1, failed),
            ).fetchall()
        )
