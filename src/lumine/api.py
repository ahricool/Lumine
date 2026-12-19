from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

import psycopg
from fastapi import FastAPI, HTTPException, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from .auth import Sessions, User, router
from .model import Agent
from .runner import Runner
from .store import Store


class NewTask(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    title: str = Field(min_length=1, max_length=60)
    goal: str = Field(min_length=1, max_length=4000)
    criteria: str = Field(min_length=1, max_length=1000)
    max_chars: int | None = Field(default=None, ge=1, le=4000)
    required: list[Annotated[str, Field(min_length=1, max_length=40)]] = Field(
        default_factory=list, max_length=10
    )
    budget: int = Field(default=7, ge=3, le=9)


class Run(BaseModel):
    rounds: int = Field(default=1, ge=1, le=10)


def create_app(dsn: str = "", agent: Agent | None = None):
    @asynccontextmanager
    async def lifespan(app):
        nonlocal runner
        runner = Runner(Store(dsn), agent or Agent())
        app.state.store = runner.store
        app.state.sessions = Sessions()
        try:
            yield
        finally:
            for task in runner.tasks.values():
                await runner.pause(task)

    runner: Runner = None
    app = FastAPI(title="Lumine", lifespan=lifespan)

    app.include_router(router)

    def get(key, user):
        if key not in runner.tasks or runner.tasks[key]["owner_id"] != user["uid"]:
            raise HTTPException(404, "任务不存在")
        return runner.tasks[key]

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
        if runner.agent.config_error:
            raise HTTPException(503, runner.agent.config_error)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        # FastAPI's default error includes submitted input, potentially a password.
        if request.url.path.startswith("/api/v1/auth/"):
            return JSONResponse({"detail": "请检查账号信息和填写内容。"}, status_code=422)
        return await request_validation_exception_handler(request, exc)

    @app.exception_handler(psycopg.Error)
    async def database_error(request: Request, exc: psycopg.Error):
        return JSONResponse({"detail": "数据库暂不可用，请稍后重试。"}, status_code=503)

    @app.get("/api/health")
    def health():
        with runner.store.connect() as db:
            db.execute("SELECT seq, id, body FROM tasks LIMIT 0")
        return {"status": "ok"}

    @app.get("/api/tasks")
    async def tasks(user: User):
        return {
            "model": runner.agent.name,
            "provider": runner.agent.provider,
            "config_error": runner.agent.config_error,
            "tasks": [
                {"id": t["id"], "title": t["title"], "status": t["status"]}
                for t in reversed(runner.tasks.values())
                if t["owner_id"] == user["uid"]
            ],
        }

    @app.post("/api/tasks", status_code=201)
    async def create(config: NewTask, user: User):
        require_model()
        return runner.create(config.model_dump(), uid=user["uid"])

    @app.get("/api/tasks/{key}")
    async def state(key: str, user: User):
        task = get(key, user)
        return {**task, "compatible": runner.compatible(task)}

    @app.post("/api/tasks/{key}/run", status_code=202)
    async def run(key: str, params: Run, user: User):
        task = get(key, user)
        if not runner.compatible(task):
            raise HTTPException(409, "无法确认模型和评估版本一致，请新建任务。")
        if task["status"] in ("运行中", "排队中"):
            raise HTTPException(409, "任务已在运行")
        require_model()
        runner.launch(task, params.rounds)
        return task

    @app.post("/api/tasks/{key}/pause")
    async def pause(key: str, user: User):
        task = get(key, user)
        await runner.pause(task)
        return task

    static = Path("web/dist")
    if static.is_dir():
        app.mount("/", StaticFiles(directory=static, html=True))
    return app


app = create_app()
