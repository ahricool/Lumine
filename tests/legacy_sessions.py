"""Reproduce pre-upgrade data and in-flight requests for legacy recovery tests only."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, PositiveInt
from starlette.routing import Mount

from lumine.api import app
from lumine.auth import User
from lumine.projects import allowed
from lumine.resources import digest, scrub
from lumine.sessions import SCOPE, detail

router = APIRouter(prefix="/api/sessions")
CONTEXT = 48000


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class NewSession(Input):
    directory_id: PositiveInt
    agent_id: PositiveInt


class Edit(Input):
    title: str | None = Field(None, min_length=1, max_length=120)
    pinned: bool | None = None
    archived: bool | None = None


class Chat(Input):
    client_id: UUID
    content: str = Field(min_length=1, max_length=16000)


class Explore(Input):
    client_id: UUID
    goal: str = Field(min_length=1, max_length=4000)
    criteria: str = Field(min_length=1, max_length=1000)
    budget: int = Field(default=7, ge=3, le=9)
    rounds: int = Field(default=1, ge=1, le=10)
    message_ids: list[PositiveInt] = Field(default_factory=list, max_length=50)
    max_chars: int | None = Field(None, ge=1, le=4000)
    required: list[Annotated[str, Field(min_length=1, max_length=40)]] = Field(
        default_factory=list, max_length=10
    )


# Apply visibility before pagination. An archived target stays readable to its owner.
@router.post("")
def create(request: Request, user: User, body: NewSession):
    uid = user["uid"]
    with request.app.state.store.session() as db:
        db.execute("SELECT pg_advisory_xact_lock(70701)")
        directory = allowed(db, uid, body.directory_id, body.agent_id)
        key = db.execute(
            """INSERT INTO chat_sessions(owner_id,host_id,directory_id,agent_id,writable)
            VALUES(%s,%s,%s,%s,%s) RETURNING id""",
            (
                uid,
                directory["host_id"],
                body.directory_id,
                body.agent_id,
                True,
            ),
        ).fetchone()["id"]
        return detail(db, uid, key)


def locked(db, uid, key):
    row = db.execute(
        "SELECT s.* " + SCOPE + " AND s.id=%s FOR NO KEY UPDATE OF s", (uid, key)
    ).fetchone()
    if not row:
        raise PermissionError
    return row


@router.post("/{key}")
def edit(key: int, request: Request, user: User, body: Edit):
    uid = user["uid"]
    with request.app.state.store.session() as db:
        locked(db, uid, key)
        if (
            body.archived
            and db.execute(
                """SELECT 1 FROM task_runs r JOIN chat_messages m ON r.task_id=m.task_id
            WHERE m.session_id=%s AND r.ended_at IS NULL""",
                (key,),
            ).fetchone()
        ):
            raise ValueError("请先停止当前运行再归档")
        db.execute(
            """UPDATE chat_sessions SET title=coalesce(%s,title),
            pinned=coalesce(%s,pinned),archived=coalesce(%s,archived) WHERE id=%s""",
            (scrub(body.title), body.pinned, body.archived, key),
        )
        return detail(db, uid, key)


def context(db, sid, selected):
    rows = db.execute(
        """SELECT m.id,m.role,m.content FROM chat_messages m
        JOIN LATERAL(SELECT state FROM task_runs WHERE task_id=m.task_id ORDER BY id DESC LIMIT 1) r ON true
        WHERE m.session_id=%s AND m.content<>''
        AND (r.state='completed' OR (%s::bigint[] IS NOT NULL AND m.role='user'))
        AND (%s::bigint[] IS NULL OR m.id=ANY(%s)) ORDER BY m.id DESC LIMIT 50""",
        (sid, selected, selected, selected),
    ).fetchall()
    if selected is not None and len(rows) != len(selected):
        raise ValueError("请选择本会话的用户消息或已完成的回复，不能重复选择")
    remaining = CONTEXT
    result = []
    for row in rows:
        if len(row["content"]) > remaining:
            if selected is not None:
                raise ValueError("所选对话超过 48000 字符，请缩小范围")
            if not result:
                result.append({**row, "content": row["content"][-remaining:]})
            break
        result.append(row)
        remaining -= len(row["content"])
    return result[::-1]


def submit(runner, uid, sid, body):
    rsi = isinstance(body, Explore)
    client = str(body.client_id)
    signature = digest(body.model_dump(mode="json"))
    with runner.store.session() as db:
        session = locked(db, uid, sid)
        existing = db.execute(
            """SELECT task_id,id message_id,request_hash FROM chat_messages
            WHERE session_id=%s AND client_id=%s""",
            (sid, client),
        ).fetchone()
        if existing:
            if existing.pop("request_hash") != signature:
                raise ValueError("消息编号已使用，请刷新会话")
            return existing
        if session["archived"]:
            raise ValueError("请先恢复会话")
        if not rsi:
            # Only the latest attempt controls the turn. An earlier paused
            # attempt must not block the session after a successful resume.
            previous = db.execute(
                """SELECT r.state,r.ended_at,
                EXISTS(SELECT FROM usage_records WHERE run_id=r.id AND state='unknown') unresolved
                FROM chat_messages m JOIN LATERAL (
                    SELECT id,state,ended_at FROM task_runs WHERE task_id=m.task_id ORDER BY id DESC LIMIT 1
                ) r ON true WHERE m.session_id=%s AND m.role='assistant'
                ORDER BY m.id DESC LIMIT 1""",
                (sid,),
            ).fetchone()
            if previous and (previous["ended_at"] is None or previous["unresolved"]):
                raise ValueError("上一轮还在执行或等待核对，请先处理")
            if previous and previous["state"] == "paused":
                raise ValueError("上一轮已暂停，请先继续或取消")
        write = not rsi
        directory = allowed(db, uid, session["directory_id"], session["agent_id"])
        goal = scrub(body.goal if rsi else body.content)
        title = " ".join(goal.split())[:60]
        if not title:
            raise ValueError("消息不能为空")
        params = {
            "title": title,
            "goal": goal,
            "criteria": body.criteria if rsi else "准确回答当前问题",
            "mode": "rsi" if rsi else "direct",
            "strategy": "load",
            "runtime": directory["spec"].get("engine", "codex"),
            "budget": body.budget if rsi else 3,
            "session_rounds": body.rounds if rsi else 1,
            "required": body.required if rsi else [],
            "max_chars": body.max_chars if rsi else None,
            "session_id": sid,
            "agent_id": session["agent_id"],
            "host_id": session["host_id"],
            "directory_id": directory["id"],
            "directory_identity": directory["identity"],
            "project_write": write,
            "context": context(db, sid, body.message_ids if rsi else None),
        }
        task = runner.create(params, uid=uid, connection=db)
        key = task["id"]
        db.execute(
            """UPDATE chat_sessions SET title=%s WHERE id=%s AND title='新会话'
            AND NOT EXISTS(SELECT FROM chat_messages WHERE session_id=%s)""",
            (title, sid, sid),
        )
        if not rsi:
            db.execute(
                "INSERT INTO chat_messages(session_id,task_id,role,content) VALUES(%s,%s,'user',%s)",
                (sid, key, goal),
            )
        msg = db.execute(
            """INSERT INTO chat_messages(session_id,task_id,role,client_id,request_hash)
            VALUES(%s,%s,%s,%s,%s) RETURNING id""",
            (sid, key, "rsi" if rsi else "assistant", client, signature),
        ).fetchone()
        runner.queue.enqueue(key, uid, params["session_rounds"], connection=db)
        return {"task_id": key, "message_id": msg["id"]}


@router.post("/{key}/messages")
def send(key: int, request: Request, user: User, body: Chat):
    return submit(request.app.state.runner, user["uid"], key, body)


@router.post("/{key}/rsi")
def explore(key: int, request: Request, user: User, body: Explore):
    return submit(request.app.state.runner, user["uid"], key, body)


app.include_router(router)
# Install the fixture routes ahead of the catch-all static mount.

app.router.routes.sort(key=lambda route: isinstance(route, Mount))
