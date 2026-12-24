"""Read-only history of pre-native project tasks."""

import asyncio
import json

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse

from .auth import User, current_user
from .projects import ONLINE, capability
from .resources import scrub

router = APIRouter(prefix="/api/sessions")
SCOPE = """FROM chat_sessions s JOIN users u ON u.id=s.owner_id
    JOIN work_directories d ON d.id=s.directory_id
    JOIN hosts h ON h.id=s.host_id JOIN agents a ON a.id=s.agent_id AND a.host_id=h.id
    LEFT JOIN directory_agents da ON da.directory_id=d.id AND da.agent_id=a.id
    WHERE s.owner_id=%s AND u.enabled AND (u.role='admin' OR (
        da.agent_id IS NOT NULL
        AND (h.config->>'shared'='true' OR h.config->'users' @> to_jsonb(u.id))
        AND (a.config->>'shared'='true' OR a.config->'users' @> to_jsonb(u.id))))"""

VIEW = f"""SELECT s.id,s.host_id,s.directory_id,s.agent_id,s.title,s.pinned,s.archived,coalesce(a.config->>'engine','codex') engine,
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
        WHEN a.config->>'enabled'<>'true' OR a.config->>'archived'='true' THEN 'Agent 已停用或归档'
        ELSE d.error END reason
    {SCOPE}"""


def public(row):
    if not row:
        raise PermissionError
    row["reason"] = row["reason"] or capability(row, row["engine"])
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
