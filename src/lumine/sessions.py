"""Each project turn owns one task. A retry reuses its frozen inputs and reply slot."""

import asyncio
import json
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, PositiveInt

from .auth import User, current_user
from .projects import ONLINE, allowed, capability
from .resources import digest, scrub

router = APIRouter(prefix="/api/sessions")
CONTEXT = 48000


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class NewSession(Input):
    directory_id: PositiveInt
    agent_id: PositiveInt
    writable: bool = False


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
SCOPE = """FROM chat_sessions s JOIN users u ON u.id=s.owner_id
    JOIN work_directories d ON d.id=s.directory_id
    JOIN hosts h ON h.id=s.host_id JOIN agents a ON a.id=s.agent_id AND a.host_id=h.id
    LEFT JOIN directory_agents da ON da.directory_id=d.id AND da.agent_id=a.id
    WHERE s.owner_id=%s AND u.enabled AND (u.role='admin' OR (
        da.agent_id IS NOT NULL AND (d.shared OR u.id=ANY(d.users))
        AND (h.config->>'shared'='true' OR h.config->'users' @> to_jsonb(u.id))
        AND (a.config->>'shared'='true' OR a.config->'users' @> to_jsonb(u.id))))"""

VIEW = f"""SELECT s.id,s.host_id,s.directory_id,s.agent_id,s.title,s.pinned,s.archived,s.writable,
    d.path,h.config->>'name' host_name,a.config->>'name' agent_name,
    greatest(s.updated_at,(SELECT max(m.updated_at) FROM chat_messages m WHERE m.session_id=s.id)) updated_at,
    coalesce((SELECT CASE WHEN EXISTS(
            SELECT FROM usage_records WHERE run_id=r.id AND state='unknown') THEN 'waiting' ELSE r.state END
        FROM chat_messages m
        JOIN LATERAL (SELECT id,state,ended_at FROM task_runs WHERE task_id=m.task_id ORDER BY id DESC LIMIT 1) r ON true
        WHERE m.session_id=s.id AND m.role<>'user'
        ORDER BY (r.ended_at IS NULL) DESC,(r.state='waiting') DESC,m.updated_at DESC LIMIT 1),'pending') state,
    h.config,h.health,{ONLINE} online,
    CASE WHEN s.archived THEN '会话已归档' WHEN d.archived THEN '目录已归档'
        WHEN da.agent_id IS NULL THEN 'Agent 已解绑'
        WHEN s.writable AND NOT d.writable THEN '目录写入权限已撤销，请新建只读会话'
        WHEN a.config->>'enabled'<>'true' OR a.config->>'archived'='true' THEN 'Agent 已停用或归档'
        ELSE d.error END reason
    {SCOPE}"""


def public(row):
    if not row:
        raise PermissionError
    row["reason"] = row["reason"] or capability(row)
    for k in ("config", "health", "online"):
        row.pop(k)
    return scrub(row)


def detail(db, uid, key):
    return public(db.execute(VIEW + " AND s.id=%s", (uid, key)).fetchone())


@router.get("")
def sessions(
    request: Request,
    user: User,
    directory_id: int | None = None,
    agent_id: int | None = None,
    archived: bool = False,
    q: str = Query("", max_length=200),
    offset: int = Query(0, ge=0),
    limit: int = Query(30, ge=1, le=100),
):
    with request.app.state.store.session() as db:
        rows = db.execute(
            VIEW
            + """ AND s.archived=%s AND (%s::int IS NULL OR s.directory_id=%s)
            AND (%s::int IS NULL OR s.agent_id=%s) AND s.title ILIKE %s
            ORDER BY s.pinned DESC,updated_at DESC,s.id DESC LIMIT %s OFFSET %s""",
            (
                user["uid"],
                archived,
                directory_id,
                directory_id,
                agent_id,
                agent_id,
                "%" + q + "%",
                limit + 1,
                offset,
            ),
        ).fetchall()
        return {
            "sessions": [public(r) for r in rows[:limit]],
            "more": len(rows) > limit,
        }


@router.post("")
def create(request: Request, user: User, body: NewSession):
    uid = user["uid"]
    with request.app.state.store.session() as db:
        db.execute("SELECT pg_advisory_xact_lock(70701)")
        directory = allowed(
            db, uid, body.directory_id, body.agent_id, write=body.writable
        )
        key = db.execute(
            """INSERT INTO chat_sessions(owner_id,host_id,directory_id,agent_id,writable)
            VALUES(%s,%s,%s,%s,%s) RETURNING id""",
            (
                uid,
                directory["host_id"],
                body.directory_id,
                body.agent_id,
                body.writable,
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


def history(db, sid, limit, before):
    # One immutable reply per turn. Partial text belongs only to the latest lease.
    return db.execute(
        """WITH page AS MATERIALIZED (
        SELECT * FROM chat_messages WHERE session_id=%s AND id<%s ORDER BY id DESC LIMIT %s
    ) SELECT m.id,m.session_id,m.task_id,m.role,m.created_at,r.id run_id,r.epoch,
        CASE WHEN EXISTS(
            SELECT FROM usage_records WHERE run_id=r.id AND state='unknown') THEN 'waiting' ELSE r.state END state,
        EXISTS(SELECT FROM usage_records WHERE run_id=r.id AND state='abandoned') abandoned,
        r.reason,CASE WHEN m.role='assistant' AND r.state<>'completed'
            THEN coalesce(e.partial,'') ELSE m.content END content,
        coalesce(log.events,'[]') events,coalesce(e.seq,0) seq,
        CASE WHEN m.role='rsi' THEN json_build_object('goal',t.body->>'goal',
            'rounds',t.body->'session_rounds','budget',t.body->'budget','calls',t.body->'calls',
            'completed',coalesce(hist.count,0),'best',hist.rounds->-1->'best'->'score') END rsi
        FROM page m JOIN tasks t ON m.task_id=t.id
        JOIN LATERAL(SELECT id,epoch,state,reason FROM task_runs WHERE task_id=m.task_id ORDER BY id DESC LIMIT 1) r ON true
        LEFT JOIN rsi_history hist ON hist.task_id=t.id
        LEFT JOIN LATERAL(SELECT max(seq) seq,
            string_agg(text,'' ORDER BY seq) FILTER(WHERE kind='text' AND r.state<>'completed') partial
            FROM chat_events WHERE run_id=r.id AND epoch=r.epoch AND message_id=m.id AND seq>0) e ON true
        LEFT JOIN LATERAL(SELECT json_agg(json_build_object('kind',kind,'text',text,
            'run_id',run_id,'epoch',epoch) ORDER BY id) events FROM chat_events
            WHERE message_id=m.id AND kind IN ('tool','file')) log ON true
        ORDER BY m.id DESC""",
        (sid, before or 2**63 - 1, limit + 1),
    ).fetchall()


@router.get("/{key}")
def conversation(
    key: int,
    request: Request,
    user: User,
    before: int | None = None,
    limit: int = Query(50, ge=1, le=100),
):
    with request.app.state.store.session() as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        session = detail(db, user["uid"], key)
        rows = history(db, key, limit, before)
        cursor = db.execute(
            "SELECT max(id) id FROM chat_events WHERE session_id=%s", (key,)
        ).fetchone()["id"]
        return {
            "session": session,
            "messages": scrub(rows[:limit][::-1]),
            "more": len(rows) > limit,
            "cursor": cursor or 0,
        }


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
        write = session["writable"] and not rsi
        directory = allowed(
            db, uid, session["directory_id"], session["agent_id"], write=write
        )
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
            "runtime": "codex",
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


@router.get("/{key}/stream")
async def stream(key: int, request: Request, user: User, after: int = Query(0, ge=0)):
    uid = user["uid"]
    store = request.app.state.store
    cursor = int(request.headers.get("last-event-id") or after)

    def page(pos):
        with store.session() as db:
            if not db.execute(
                "SELECT 1 " + SCOPE + " AND s.id=%s", (uid, key)
            ).fetchone():
                raise PermissionError
            return db.execute(
                """SELECT * FROM chat_events WHERE session_id=%s AND id>%s ORDER BY id LIMIT 100""",
                (key, pos),
            ).fetchall()

    initial = await asyncio.to_thread(page, cursor)

    async def generate():
        nonlocal cursor
        yield "retry: 1200\n\n"
        batch = initial
        next_check = 0
        while not await request.is_disconnected():
            if asyncio.get_running_loop().time() >= next_check:
                current = await asyncio.to_thread(current_user, request)
                if not current or current["uid"] != uid:
                    return
                next_check = asyncio.get_running_loop().time() + 6
                yield ": connected\n\n"
            for row in batch:
                cursor = row["id"]
                yield f"id: {cursor}\ndata: {json.dumps(row, ensure_ascii=False)}\n\n"
            if len(batch) < 100:
                await store.signals.wait(f"chat:{key}", 0.7)
            try:
                batch = await asyncio.to_thread(page, cursor)
            except PermissionError:
                return

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store"},
    )
