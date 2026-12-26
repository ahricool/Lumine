import asyncio
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal

import psycopg
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from . import bridge, console, native, projects, sessions
from .auth import Sessions, User, router
from .model import Agent
from .provision import Provisioner
from .resources import Strategy, Tags, scrub
from .runner import Runner
from .scheduler import authorize
from .signals import check_worker_packet, notify
from .store import STATES, Store, fetch


class NewTask(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    mode: Literal["direct", "rsi"] = "rsi"
    strategy: Strategy | None = None
    host_id: int | None = Field(None, gt=0)
    agent_id: int | None = Field(None, gt=0)
    workspace_id: int | None = Field(None, gt=0)
    directory_id: int | None = Field(None, gt=0)
    priority: int = Field(0, ge=-10, le=10)
    seconds: int = Field(3600, ge=1, le=86400)
    call_limit: int = Field(200, ge=1, le=10000)
    runtime: Literal["api", "codex", "agy", "claude"] | None = None
    model_filter: str = Field("", max_length=150)
    tags: Tags = []
    title: str = Field(min_length=1, max_length=60)
    goal: str = Field(min_length=1, max_length=4000)
    criteria: str = Field(min_length=1, max_length=1000)
    max_chars: int | None = Field(default=None, ge=1, le=4000)
    required: list[Annotated[str, Field(min_length=1, max_length=40)]] = Field(
        default_factory=list, max_length=10
    )
    budget: int = Field(default=7, ge=3, le=9)


class TaskAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: int = Field(gt=0)
    token: str = Field(pattern="^[0-9a-f]{32}$")
    choice: Literal["allow", "deny", "answer"]
    text: str = ""


class Run(BaseModel):
    call_ids: list[int] = Field(default_factory=list, max_length=10000)
    expected: int | None = None
    rounds: int = Field(default=1, ge=1, le=10)


def create_app(dsn: str = "", agent: Agent | None = None):
    @asynccontextmanager
    async def lifespan(app):
        nonlocal runner
        runner = Runner(Store(dsn), agent or Agent(), control_center=True)
        app.state.store = runner.store
        app.state.runner = runner
        runner.store.open_pool()
        runner.start()
        inventory = (
            asyncio.create_task(runner.inventory.poll()) if agent is None else None
        )
        app.state.sessions = Sessions()
        provisioner = Provisioner(runner.store)
        provisioner.start()
        try:
            yield
        finally:
            await provisioner.close()
            if inventory:
                inventory.cancel()
                await asyncio.gather(inventory, return_exceptions=True)
            await runner.close()
            await runner.store.close()

    runner: Runner = None
    app = FastAPI(title="Lumine", lifespan=lifespan)

    app.include_router(router)

    app.include_router(console.router)
    app.include_router(bridge.router)
    app.include_router(projects.router)
    app.include_router(sessions.router)
    app.include_router(native.router)

    @app.exception_handler(KeyError)
    async def missing(request, exc):
        return JSONResponse({"detail": "任务不存在"}, status_code=404)

    @app.exception_handler(PermissionError)
    async def denied(request, exc):
        return JSONResponse({"detail": "资源不可用"}, status_code=403)

    @app.exception_handler(ValueError)
    async def conflict(request, exc):
        return JSONResponse({"detail": scrub(str(exc))}, status_code=409)

    @app.middleware("http")
    async def local_writes(request: Request, call_next):
        if (
            request.method in {"POST", "PATCH", "DELETE"}
            and request.headers.get("X-Lumine") != "agent"
        ):
            return JSONResponse({"detail": "缺少请求标记"}, status_code=403)
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    def require_model():
        if runner.worker_only:
            raise HTTPException(
                409, "默认 SSH 执行已停用，请手动添加 Worker 和 Agent 后新建任务"
            )
        if runner.agent.config_error:
            raise HTTPException(503, runner.agent.config_error)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        # FastAPI's default error includes submitted input, potentially a password.
        return JSONResponse(
            {"detail": "请检查填写内容、字段长度和预算范围。"}, status_code=422
        )

    @app.exception_handler(psycopg.Error)
    async def database_error(request: Request, exc: psycopg.Error):
        return JSONResponse({"detail": "数据库暂不可用，请稍后重试。"}, status_code=503)

    @app.get("/api/health")
    def health():
        with runner.store.connect() as db:
            db.execute("SELECT seq, id, body FROM tasks LIMIT 0")
        return {"status": "ok"}

    @app.get("/api/tasks")
    def tasks(
        user: User,
        state: str = "",
        mode: Literal["direct", "rsi"] | None = None,
        linked: bool | None = None,
        host: int | None = None,
        agent: int | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        offset: int = 0,
        limit: int = 30,
        order: Literal["asc", "desc"] = "desc",
        q: str = "",
    ):
        conditions = ["t.owner_id=%s"]
        params = [user["uid"]]
        for value, clause in (
            (host, "coalesce(r.host_id,(t.body->>'host_id')::int)=%s"),
            (agent, "coalesce(r.agent_id,(t.body->>'agent_id')::int)=%s"),
            (mode, "coalesce(t.body->>'mode','rsi')=%s"),
            (since, "t.created_at>=%s"),
            (until, "t.created_at<%s"),
            (q, "t.body->>'title' ilike %s"),
        ):
            if value:
                conditions.append(clause)
                params.append(
                    "%" + value + "%" if clause.endswith("ilike %s") else value
                )
        if linked is not None:
            conditions.append("(t.body->>'session_id' IS NOT NULL)=%s")
            params.append(linked)
        if state:
            conditions.append(
                "(r.state=%s OR (r.state IS NULL AND t.body->>'status'=%s))"
            )
            params.extend([state, STATES.get(state, state)])
        limit = max(1, min(100, limit))
        with runner.store.session() as db:
            rows = db.execute(
                f"""SELECT t.id,t.created_at,t.body->>'title' title,t.body->>'status' status,
                coalesce(t.body->>'mode','rsi') mode,r.state,r.reason,r.id run_id,
                (t.body->>'session_id')::int session_id,
                (t.body->>'host_id')::int requested_host_id,(t.body->>'agent_id')::int requested_agent_id,
                r.host_id actual_host_id,r.agent_id actual_agent_id,
                coalesce(r.host_id,(t.body->>'host_id')::int) host_id,
                coalesce(r.agent_id,(t.body->>'agent_id')::int) agent_id
                FROM tasks t LEFT JOIN LATERAL(SELECT * FROM task_runs WHERE task_id=t.id ORDER BY id DESC LIMIT 1) r ON true
                WHERE {" AND ".join(conditions)} ORDER BY t.seq {order} LIMIT %s OFFSET %s""",
                [*params, limit + 1, max(0, offset)],
            ).fetchall()
        for row in rows:
            row["status"] = STATES.get(row["state"], row["status"])
        return scrub(
            {
                "model": runner.agent.name,
                "provider": runner.agent.provider,
                "config_error": None
                if runner.worker_only
                else runner.agent.config_error,
                "tasks": rows[:limit],
                "more": len(rows) > limit,
            }
        )

    @app.post("/api/tasks", status_code=201)
    def create(config: NewTask, user: User):
        if not config.strategy and (
            (runner.worker_only)
            or config.agent_id
            or config.host_id
            or config.runtime
            or config.tags
            or config.directory_id
            or config.workspace_id
            or config.mode == "direct"
        ):
            config.strategy = "load"
        if not config.strategy:
            require_model()
        return scrub(runner.create(config.model_dump(), uid=user["uid"]))

    @app.get("/api/tasks/{key}")
    def state(key: str, user: User, known_rounds: int | None = None):
        with runner.store.session() as db:
            task = fetch(db, key, user["uid"], known_rounds=known_rounds)
            task["prompts"] = (
                [
                    dict(row["prompt"], request_id=row["id"])
                    for row in db.execute(
                        """SELECT q.id,q.payload->'prompt' AS prompt
                    FROM worker_requests q JOIN task_runs r ON r.id=q.run_id
                    WHERE r.id=%s AND r.owner_id=%s AND r.state='running' AND r.epoch=q.epoch
                    AND q.sent AND NOT q.cancelling AND q.response IS NULL AND q.payload ? 'prompt'
                    AND r.expires>clock_timestamp() AND r.deadline>clock_timestamp()
                    ORDER BY q.id""",
                        (task.get("run_id"), user["uid"]),
                    )
                ]
                if task.get("mode") == "rsi" and task["state"] == "running"
                else []
            )
            assigned = (
                db.execute(
                    "SELECT host_id,agent_id FROM task_runs WHERE id=%s",
                    (task["run_id"],),
                ).fetchone()
                if task.get("run_id")
                else {}
            )
            for field in ("host_id", "agent_id"):
                task["requested_" + field] = task.get(field)
                task["actual_" + field] = assigned.get(field)
        reason = runner.incompatibility(task)
        if known_rounds == len(task.get("history", [])):
            task.pop("history", None)
        return scrub({**task, "compatible": not reason, "incompatible_reason": reason})

    @app.post("/api/tasks/{key}/answer")
    def answer(key: str, body: TaskAnswer, user: User):
        with runner.store.session() as db:
            row = db.execute(
                """SELECT r.host_id,r.agent_id,r.requirements,q.id,q.call_id,q.run_id,q.epoch
              FROM worker_requests q
              JOIN task_runs r ON r.id=q.run_id JOIN worker_links l ON l.session=q.session AND l.host_id=r.host_id
              WHERE q.id=%s AND r.task_id=%s AND r.owner_id=%s AND q.epoch=r.epoch AND r.state='running'
              AND r.expires>clock_timestamp() AND r.deadline>clock_timestamp()
              AND q.sent AND NOT q.cancelling AND q.response IS NULL AND q.payload->'prompt'->>'token'=%s
              FOR UPDATE OF q""",
                (body.request_id, key, user["uid"], body.token),
            ).fetchone()
            if not row:
                raise ValueError("请求已失效，请刷新任务")
            person = db.execute(
                "SELECT id,role,enabled FROM users WHERE id=%s", (user["uid"],)
            ).fetchone()
            authorize(
                db,
                person,
                dict(
                    row["requirements"],
                    host_id=row["host_id"],
                    agent_id=row["agent_id"],
                ),
            )
            reply = scrub(body.model_dump(exclude={"request_id"}))
            ids = {k: row[k] for k in ("id", "call_id", "run_id", "epoch")}
            check_worker_packet({"type": "task_answer", **ids, **reply})
            db.execute(
                "UPDATE worker_requests SET payload=%s WHERE id=%s",
                (Jsonb({"answer": reply}), body.request_id),
            )
            notify(db, f"host:{row['host_id']}")
        return {"accepted": True}

    @app.post("/api/tasks/{key}/{action}", status_code=202)
    async def control(
        key: str,
        action: Literal[
            "run", "resume", "retry", "confirm", "abandon", "pause", "cancel"
        ],
        user: User,
        params: Run | None = None,
    ):
        uid = user["uid"]
        params = params or Run()
        if action in ("pause", "cancel"):
            task = await asyncio.to_thread(
                runner.queue.control, key, uid, action, params.expected
            )
            for _ in range(20):
                if task["state"] not in ("pausing", "cancelling"):
                    break
                await asyncio.sleep(0.08)
                task = await asyncio.to_thread(runner.store.get, key, uid)
            return scrub(task)
        task = await asyncio.to_thread(runner.store.get, key, uid)
        if not task.get("strategy") and action != "abandon":
            require_model()
        return scrub(
            await asyncio.to_thread(
                runner.queue.enqueue,
                key,
                uid,
                params.rounds,
                action,
                params.expected,
                params.call_ids,
            )
        )

    static = Path("web/dist")
    if static.is_dir():
        app.mount("/", StaticFiles(directory=static, html=True))
    return app


app = create_app()
