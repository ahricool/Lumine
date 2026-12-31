"""Worker-backed native sessions and authorized cache subscriptions."""

import asyncio
import json
from collections import deque
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, PositiveInt

from . import native_cache, slash
from .auth import User, current_user
from .chat_stream import StreamFilter
from .console import audit
from .projects import allowed
from .resources import scrub
from .signals import PacketTooLarge

router = APIRouter(prefix="/api/native")


class Target(BaseModel):
    model_config = ConfigDict(extra="forbid")
    directory_id: PositiveInt
    agent_id: PositiveInt


class Read(Target):
    thread: UUID
    before: int | None = Field(None, gt=0)
    revision: str = Field("", max_length=150)


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    model: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._:/+@\[\]-]{0,149}$")
    effort: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    fast: bool | None = None


class Send(Target):
    selection: Selection | None = None
    thread: UUID | None = None
    content: str = Field(min_length=1)
    client_id: UUID


class Control(Target):
    client_id: UUID


class ThreadControl(Control):
    thread: UUID | None = None


class Preview(ThreadControl):
    thread: UUID
    known: int | None = Field(default=None, ge=0)


class Stop(Control):
    from_reminder: bool = False


class Steer(ThreadControl):
    message_id: UUID
    content: str = Field(min_length=1)


class Answer(Control):
    token: str = Field(pattern="^[0-9a-f]{32}$")
    choice: Literal["allow", "deny", "answer"]
    text: str = ""


def can_control(db, uid, body, link):
    return bool(
        db.execute(
            """SELECT 1 FROM native_permits WHERE id=%s AND owner_id=%s
        AND directory_id=%s AND agent_id=%s AND link=%s
        AND sent AND NOT uncertain AND NOT stopping AND (expires IS NULL OR expires>now())
        AND (%s::uuid IS NULL OR thread=%s)""",
            (
                body.client_id,
                uid,
                body.directory_id,
                body.agent_id,
                link,
                getattr(body, "thread", None),
                getattr(body, "thread", None),
            ),
        ).fetchone()
    )


def target(db, uid, body):
    # The permit FK needs KEY SHARE on hosts. Lock it before worker_links,
    # in the same order as heartbeat and reconnect.
    d = allowed(
        db, uid, body.directory_id, body.agent_id, lock_host=isinstance(body, Send)
    )
    link = db.execute(
        "SELECT session,version,connection,instance FROM worker_links WHERE host_id=%s FOR SHARE",
        (d["host_id"],),
    ).fetchone()
    if not link:
        raise ValueError("Worker 已断线")
    minor = int(link["version"].split(".")[1])
    if minor < 4:
        raise ValueError("原生会话需要管理员手动更新 Worker 至 2.4 或更高版本")
    if isinstance(body, Steer) and minor < 7:
        raise ValueError("连续发送需要管理员手动更新 Worker 至 2.7.0 或更高版本")
    d["worker_minor"] = minor
    d["route"] = link["connection"] or link["session"]
    d["supervised"] = bool(link["instance"])
    return d, link["session"]


def dispatchable(store, link, msg, connection):
    """Recheck at the process holding the authenticated Worker, including after a relay delay."""
    if msg["type"] == "native_stop":
        return True
    uid = msg.pop("uid")
    body = Target(directory_id=msg["directory_id"], agent_id=msg["agent_id"])
    try:
        with store.session() as db:
            d, current = target(db, uid, body)
            if (
                current != link
                or d["route"] != connection
                or d["spec"].get("engine", "codex") != msg["engine"]
                or d["path"] != msg["project"]["path"]
            ):
                return False
            if msg["op"] in ("answer", "steer", "preview"):
                control = ThreadControl(
                    **body.model_dump(),
                    client_id=msg["client_id"],
                    thread=msg.get("thread"),
                )
                return can_control(db, uid, control, link)
            if msg["op"] == "send":
                return bool(
                    db.execute(
                        """UPDATE native_permits SET sent=true, rpc_id=%s, started_at=now(),
                    expires=CASE WHEN remind_after IS NULL THEN expires END
                    WHERE id=%s AND owner_id=%s AND directory_id=%s AND agent_id=%s
                    AND engine=%s AND thread IS NOT DISTINCT FROM %s::uuid
                    AND link=%s AND NOT sent AND NOT uncertain AND expires>now()
                    RETURNING id""",
                        (
                            msg["id"] if d["supervised"] else None,
                            msg["client_id"],
                            uid,
                            body.directory_id,
                            body.agent_id,
                            msg["engine"],
                            msg.get("thread"),
                            link,
                        ),
                    ).fetchone()
                )
            return True
    except (PermissionError, ValueError):
        return False


def session_busy(db, body, engine):
    return (
        body.thread is not None
        and db.execute(
            """SELECT 1 FROM native_permits
        WHERE directory_id=%s AND engine=%s AND thread=%s""",
            (body.directory_id, engine, body.thread),
        ).fetchone()
        is not None
    )


def bind_thread(store, uid, body, link, thread):
    # A fresh CLI supplies its UUID at startup. Keep the binding on a lost reply.
    with store.session() as db:
        db.execute("SELECT pg_advisory_xact_lock(70701)")
        bound = db.execute(
            """UPDATE native_permits p SET thread=%s
            WHERE id=%s AND owner_id=%s AND link=%s AND thread IS NULL
            AND NOT EXISTS (SELECT FROM native_permits n WHERE n.directory_id=p.directory_id
                AND n.engine=p.engine AND n.thread=%s)""",
            (thread, body.client_id, uid, link, thread),
        )
        if bound.rowcount != 1:
            raise ValueError("无法关联原生会话，请核对调用记录")


def permit(db, uid, d, body, link, reminder, selection):
    host = d["host_id"]
    cfg = d["config"]
    if (
        cfg["maintenance"]
        or not cfg["accepting"]
        or db.execute(
            "SELECT 1 FROM worker_deployments WHERE host_id=%s AND state IN ('queued','deploying','connecting')",
            (host,),
        ).fetchone()
    ):
        raise ValueError("主机正在维护或已停止接单")
    engine = d["spec"].get("engine", "codex")
    if session_busy(db, body, engine):
        raise ValueError("该会话有运行中或待核对的调用")
    # Old Workers key steering by directory and Agent, so a second process
    # would overwrite the first one's control channel.
    if (
        d["worker_minor"] < 8
        and db.execute(
            "SELECT 1 FROM native_permits WHERE directory_id=%s AND agent_id=%s AND link=%s",
            (body.directory_id, body.agent_id, link),
        ).fetchone()
    ):
        raise ValueError("同一 Agent 并行对话需手动更新 Worker 至 2.8.0 或更高版本")
    if db.execute(
        "SELECT 1 FROM audit_logs WHERE action='native.send' AND details->>'request'=%s",
        (str(body.client_id),),
    ).fetchone():
        raise ValueError("该请求已提交，请刷新原生记录核对结果")
    db.execute(
        """INSERT INTO native_permits(id,owner_id,host_id,agent_id,directory_id,engine,thread,link,expires,remind_after,selection)
       VALUES(%s,%s,%s,%s,%s,%s,%s,%s,now()+make_interval(secs=>%s),%s,%s)""",
        (
            body.client_id,
            uid,
            host,
            body.agent_id,
            d["id"],
            engine,
            body.thread,
            link,
            d["spec"]["seconds"] + 20,
            reminder,
            selection,
        ),
    )
    audit(
        db,
        {"uid": uid},
        "native.send",
        host,
        {
            "request": str(body.client_id),
            "directory_id": body.directory_id,
            "agent_id": body.agent_id,
        },
    )


def prepare(store, uid, body, op):
    with store.session() as db:
        if op == "send":
            db.execute("SELECT pg_advisory_xact_lock(70701)")
        d, link = target(db, uid, body)
        wants_models = op == "models" or isinstance(body, Send) and body.selection
        if wants_models and d["worker_minor"] < 15:
            raise ValueError("模型选择需要管理员手动更新 Worker 至 2.15.0 或更高版本")
        if op == "preview" and d["worker_minor"] < 14:
            raise ValueError("实时进度恢复需要 Worker 2.14.0 或更高版本")
        if op in ("answer", "steer", "preview") and not can_control(
            db, uid, body, link
        ):
            raise PermissionError
        if op in ("send", "steer"):
            if not body.content.strip():
                raise ValueError("请输入消息")
            body.content = scrub(body.content)
            command = slash.parse(
                d["spec"].get("engine", "codex"),
                body.content,
                getattr(body, "thread", None),
            )
            if command and getattr(body, "selection", None):
                raise ValueError("斜杠命令不能附带模型设置")
            if command and op == "steer":
                raise ValueError("请等待当前回复结束后再发送命令")
            if command and d["worker_minor"] < 9:
                raise ValueError(
                    "斜杠命令需要管理员手动更新 Worker 至 2.9.0 或更高版本"
                )
        timeout = 25
        if op == "send":
            # Only supervised 2.11+ Workers accept an open-ended native turn.
            seconds = d["spec"]["seconds"]
            reminder = seconds if d["supervised"] and d["worker_minor"] >= 11 else None
            # SQL NULL leaves preferences alone. An empty object restores CLI defaults.
            selection = None
            if (
                not command
                and "selection" in body.model_fields_set
                and d["worker_minor"] >= 15
            ):
                selection = Jsonb(body.selection.model_dump() if body.selection else {})
            permit(db, uid, d, body, link, reminder, selection)
            timeout = None if reminder is not None else seconds
        packet = dict(
            type=f"native_{op}" if op in ("answer", "steer") else "native",
            uid=uid,
            op=op,
            id=uuid4().hex,
            engine=d["spec"].get("engine", "codex"),
            project={
                "path": d["path"],
                "identity": d["identity"],
                "write": op == "send",
                "auto_edit": d["auto_edit"],
            },
            timeout=timeout,
            **body.model_dump(mode="json"),
        )
        if op == "send" and d["worker_minor"] >= 14:
            # Presentation boundary only. Never take session identity or message
            # offsets from the browser when reconstructing an ongoing turn.
            packet["after_id"] = 0
            if body.thread:
                latest = db.execute(
                    """SELECT payload->'messages'->-1->>'id' AS last_id FROM native_cache
                       WHERE directory_id=%s AND agent_id=%s AND thread=%s""",
                    native_cache.key(body),
                ).fetchone()
                packet["after_id"] = (
                    int(latest["last_id"]) if latest and latest["last_id"] else None
                )
        return link, d["route"], d["supervised"], packet


def remember_selection(db, row, thread):
    if row["selection"] is None:
        return
    key = row["owner_id"], row["directory_id"], row["agent_id"], thread
    if row["selection"]:
        # Unbinding an Agent while the CLI starts must not break its receipt.
        if not db.execute(
            """SELECT 1 FROM directory_agents WHERE directory_id=%s AND agent_id=%s
               FOR KEY SHARE""",
            (row["directory_id"], row["agent_id"]),
        ).fetchone():
            return
        db.execute(
            """INSERT INTO native_model_preferences VALUES (%s,%s,%s,%s,%s)
               ON CONFLICT (owner_id,directory_id,agent_id,thread)
               DO UPDATE SET selection=excluded.selection""",
            (*key, Jsonb(row["selection"])),
        )
    else:
        db.execute(
            """DELETE FROM native_model_preferences
               WHERE owner_id=%s AND directory_id=%s AND agent_id=%s AND thread=%s""",
            key,
        )


def record(link, msg):
    """Commit a supervised receipt even if the original HTTP process is gone."""
    data = msg["data"]
    thread = data.get("thread") or (
        data.get("delta") if data.get("kind") == "ready" else None
    )
    if thread:
        thread = UUID(thread)
    with link.store.session() as db:
        if thread:
            db.execute("SELECT pg_advisory_xact_lock(70701)")
        if not link.current(db):
            return None
        row = db.execute(
            """SELECT * FROM native_permits WHERE id=%s AND link=%s AND host_id=%s
               AND rpc_id=%s AND sent FOR UPDATE""",
            (msg["client_id"], link.session, link.host, msg["id"]),
        ).fetchone()
        if not row:
            return False
        if thread and row["thread"] != thread:
            if (
                row["thread"]
                or db.execute(
                    """SELECT 1 FROM native_permits WHERE directory_id=%s AND engine=%s AND thread=%s""",
                    (row["directory_id"], row["engine"], thread),
                ).fetchone()
            ):
                db.execute(
                    "UPDATE native_permits SET uncertain=true WHERE id=%s", (row["id"],)
                )
                return False
            db.execute(
                "UPDATE native_permits SET thread=%s WHERE id=%s", (thread, row["id"])
            )
        # On reconnect the terminal receipt may be the first one we see.
        if (
            thread
            and row["selection"] is not None
            and (
                data.get("kind") == "ready"
                or data.get("thread")
                and not data.get("error")
            )
        ):
            remember_selection(db, row, thread)
            db.execute(
                "UPDATE native_permits SET selection=NULL WHERE id=%s", (row["id"],)
            )
        if "prompt" in data:
            db.execute(
                "UPDATE native_permits SET prompt=%s WHERE id=%s",
                (Jsonb(scrub(data["prompt"])), row["id"]),
            )
        elif "delta" not in data:
            body = Target(directory_id=row["directory_id"], agent_id=row["agent_id"])
            native_cache.invalidate(db, body, thread or row["thread"])
            if data.get("unknown") or not (
                thread or data.get("error") or isinstance(data.get("output"), str)
            ):
                db.execute(
                    "UPDATE native_permits SET uncertain=true,prompt=NULL WHERE id=%s",
                    (row["id"],),
                )
            else:
                db.execute("DELETE FROM native_permits WHERE id=%s", (row["id"],))
        return True


def finish(store, uid, body, link, outcome):
    if isinstance(body, Send):
        with store.session() as db:
            if outcome.get("thread"):
                row = db.execute(
                    """SELECT * FROM native_permits WHERE id=%s AND link=%s
                       AND owner_id=%s AND rpc_id IS NULL FOR UPDATE""",
                    (body.client_id, link, uid),
                ).fetchone()
                if row:
                    remember_selection(db, row, outcome["thread"])
            native_cache.invalidate(db, body, outcome.get("thread") or body.thread)
            db.execute(
                (
                    "UPDATE native_permits SET uncertain=true"
                    if outcome.get("unknown")
                    else "DELETE FROM native_permits"
                )
                + " WHERE id=%s AND link=%s AND owner_id=%s AND rpc_id IS NULL",
                (body.client_id, link, uid),
            )
    with store.session() as db:
        directory, current = target(db, uid, body)
        if current != link:
            raise ValueError("Worker 连接已变化，请刷新核对")
        if isinstance(body, Preview) and not can_control(db, uid, body, link):
            raise PermissionError
        if isinstance(body, Read):
            outcome["busy"] = session_busy(
                db, body, directory["spec"].get("engine", "codex")
            )
    return scrub(outcome)


@router.get("/permits")
def permits(request: Request, user: User):
    with request.app.state.store.session() as db:
        rows = db.execute(
            """SELECT p.id,p.directory_id,p.agent_id,p.thread,p.owner_id=%s AS own,p.stopping,
          CASE WHEN p.owner_id=%s AND NOT p.uncertain AND NOT p.stopping THEN p.prompt END AS prompt,
          (p.uncertain OR coalesce(p.expires<now(),false) OR l.session IS NULL) AS review,
          (extract(epoch FROM now()-p.started_at)*1000)::bigint AS elapsed_ms,
          CASE WHEN p.owner_id=%s AND NOT p.stopping THEN p.remind_after END AS remind_after
          FROM native_permits p LEFT JOIN worker_links l ON p.link=l.session
          WHERE owner_id=%s OR %s""",
            (
                user["uid"],
                user["uid"],
                user["uid"],
                user["uid"],
                user["role"] == "admin",
            ),
        ).fetchall()
        for row in rows:
            if row["review"] or row["elapsed_ms"] is None:
                row.pop("elapsed_ms")
                row.pop("remind_after")
            if not row["prompt"] or row["review"]:
                row.pop("prompt")
            else:
                try:
                    target(
                        db,
                        user["uid"],
                        Target(
                            directory_id=row["directory_id"], agent_id=row["agent_id"]
                        ),
                    )
                except (PermissionError, ValueError):
                    row.pop("prompt")
        return rows


def live_route(store, link, msg):
    """A sent turn may still finish offline. Other RPCs belong to one socket."""
    with store.session() as db:
        row = db.execute(
            """SELECT coalesce(connection,session) route, heartbeat>now()-interval '20 seconds' online
               FROM worker_links WHERE session=%s""",
            (link,),
        ).fetchone()
        if not row:
            return None
        if msg["op"] == "send":
            permit = db.execute(
                """SELECT sent, rpc_id FROM native_permits WHERE id=%s AND link=%s
                    AND NOT uncertain AND (expires IS NULL OR expires>now())""",
                (msg["client_id"], link),
            ).fetchone()
            if not permit:
                return None
            if permit["sent"] and permit["rpc_id"] == msg["id"]:
                return link
        return row["route"] if row["online"] else None


async def exchange(store, uid, body, op, preview=None):
    link, route, supervised, msg = await asyncio.to_thread(
        prepare, store, uid, body, op
    )
    relay = store.signals.relay
    address = (link if op == "send" else route) + "." + msg["id"]
    queue = relay.routes[address] = asyncio.Queue()
    stream = StreamFilter()
    outcome = {"unknown": True, "error": "Worker 未确认结果，请刷新原生会话核对"}
    try:
        await relay.deliver(store, route, msg, to_worker=True)
        timeout = msg["timeout"]
        async with asyncio.timeout(None if timeout is None else timeout + 12):
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), 3)
                except TimeoutError:
                    current = await asyncio.to_thread(live_route, store, link, msg)
                    if not current:
                        break
                    if current != route and not (op == "send" and current == link):
                        # A preview read and a single-use answer token can follow
                        # a supervised reconnect. Never replay sends or follow-ups.
                        if op not in ("answer", "preview") or not supervised:
                            break
                        relay.remove(address)
                        route = current
                        address = route + "." + msg["id"]
                        relay.routes[address] = queue
                        await relay.deliver(store, route, msg, to_worker=True)
                    continue
                if item.get("kind") == "ready" and op == "send":
                    if not body.thread and item.get("delta"):
                        thread = UUID(item["delta"])
                        if not supervised:
                            await asyncio.to_thread(
                                bind_thread, store, uid, body, link, thread
                            )
                        body.thread = thread
                    preview.append(
                        {
                            "ready": True,
                            "native_id": str(body.thread) if body.thread else None,
                        }
                    )
                    continue
                if item.get("kind") == "shared" and op == "send":
                    preview.append({"shared": True})
                    continue
                if "prompt" in item and op == "send":
                    preview.append({"prompt": scrub(item["prompt"])})
                    continue
                if "delta" not in item:
                    outcome = item
                    break
                if preview is not None and len(preview) < preview.maxlen - 2:
                    text = (
                        stream.text(item["delta"])
                        if item["kind"] == "text"
                        else scrub(item["delta"])
                    )
                    if text:
                        frame = {"delta": text, "kind": item["kind"]}
                        for key in ("after", "segment"):
                            if type(item.get(key)) is int and 0 <= item[key] < 2**31:
                                frame[key] = item[key]
                        preview.append(frame)
    except PacketTooLarge as exc:
        outcome = {"error": str(exc)}
    except (TimeoutError, asyncio.QueueFull):
        pass
    finally:
        relay.remove(address)
        outcome = await asyncio.to_thread(finish, store, uid, body, link, outcome)
    if outcome.get("error"):
        raise ValueError(outcome["error"])
    return outcome


def begin_refresh(store, uid, body, force):
    with store.session() as db:
        _, link = target(db, uid, body)
        claimed = native_cache.claim(db, body, force)
        if claimed:
            return link, *claimed


def complete_refresh(store, uid, body, link, token, data):
    with store.session() as db:
        _, current = target(db, uid, body)
        if current != link:
            raise ValueError("Worker 连接已变化，请刷新核对")
        native_cache.publish(db, body, token, data)


async def refresh(store, uid, body, *, force=False):
    reading = isinstance(body, Read)
    if reading and body.before:
        return await exchange(store, uid, body, "read")
    claimed = await asyncio.to_thread(begin_refresh, store, uid, body, force)
    if not claimed:
        return
    link, token, revision = claimed
    if reading:
        # Never let a client-supplied revision certify unrelated cached text.
        if force and body.revision != revision:
            revision = ""
        body = body.model_copy(update={"revision": revision or ""})
    try:
        result = await exchange(store, uid, body, "read" if reading else "list")
        await asyncio.to_thread(complete_refresh, store, uid, body, link, token, result)
        return result
    except (Exception, asyncio.CancelledError) as exc:
        missing = str(exc) == "原生会话不存在或不属于当前目录"
        await asyncio.to_thread(release_refresh, store, body, token, missing)
        raise


def release_refresh(store, body, token, missing):
    with store.session() as db:
        native_cache.release(db, body, token, missing)


def cached_page(store, uid, body, known=None):
    with store.session() as db:
        target(db, uid, body)
        return native_cache.snapshot(db, body, known)


def authorized_page(socket, uid, body, known):
    user = current_user(socket)
    if not user or user["uid"] != uid:
        raise PermissionError
    return cached_page(socket.app.state.store, uid, body, known)


@router.websocket("/watch")
async def watch(
    socket: WebSocket,
    uid: int,
    directory_id: int,
    agent_id: int,
    thread: UUID | None = None,
    known: UUID | None = None,
):
    origin = socket.headers.get("origin", "")
    if origin not in (
        "https://" + socket.headers["host"],
        "http://" + socket.headers["host"],
    ):
        await socket.close(code=4403)
        return
    await socket.accept()
    store = socket.app.state.store
    force = False
    try:
        body = Target(directory_id=directory_id, agent_id=agent_id)
        if thread:
            body = Read(**body.model_dump(), thread=thread)
        while True:
            row = await asyncio.to_thread(authorized_page, socket, uid, body, known)
            if row and row["payload"] is not None:
                known = row["version"]
                await socket.send_json({**row["payload"], "version": str(known)})
            if force or not row or row["due"]:
                updated = await refresh(store, uid, body, force=force)
                if force:
                    # The browser may be recovering from a failed history page.
                    # Acknowledge a manual refresh even for unchanged text.
                    known = None
                    force = False
                if updated is not None:
                    # Another replica may have superseded this response. Only
                    # publish the committed version and recheck the login first.
                    continue
            try:
                event = await asyncio.wait_for(
                    socket.receive(), 2 if row and row["version"] else 0.25
                )
            except TimeoutError:
                continue
            if event["type"] == "websocket.disconnect":
                return
            if event.get("text") != "refresh":
                await socket.close(code=4400)
                return
            force = True
    except WebSocketDisconnect:
        return
    except PermissionError:
        await socket.close(code=4403)
    except ValueError as exc:
        await socket.send_json({"error": scrub(str(exc))})
        await socket.close(code=4409)


async def http_page(store, uid, body, prefer_cache):
    if not prefer_cache or getattr(body, "before", None):
        return await refresh(store, uid, body, force=True)
    # HTTP fallback uses the same claim as WebSocket subscribers. Wait only
    # on a cold miss, then read the winning snapshot, not a late RPC result.
    deadline = asyncio.get_running_loop().time() + 40
    while True:
        row = await asyncio.to_thread(cached_page, store, uid, body)
        if row and row["payload"] is not None and not row["due"]:
            return row["payload"]
        if asyncio.get_running_loop().time() >= deadline:
            raise ValueError("会话同步超时，请重试")
        if (not row or row["due"]) and await refresh(store, uid, body) is not None:
            continue
        await asyncio.sleep(0.25)


@router.post("/models")
async def models(request: Request, user: User, body: Target):
    return await exchange(request.app.state.store, user["uid"], body, "models")


@router.post("/preference")
def preference(request: Request, user: User, body: Read):
    with request.app.state.store.session() as db:
        target(db, user["uid"], body)
        row = db.execute(
            """SELECT selection FROM native_model_preferences
               WHERE owner_id=%s AND directory_id=%s AND agent_id=%s AND thread=%s""",
            (user["uid"], body.directory_id, body.agent_id, body.thread),
        ).fetchone()
        return {"selection": row["selection"] if row else None}


@router.post("/list")
async def listing(
    request: Request, user: User, body: Target, prefer_cache: bool = False
):
    return await http_page(request.app.state.store, user["uid"], body, prefer_cache)


@router.post("/read")
async def read(request: Request, user: User, body: Read, prefer_cache: bool = False):
    return await http_page(request.app.state.store, user["uid"], body, prefer_cache)


@router.post("/send")
async def send(request: Request, user: User, body: Send):
    # Keep the turn alive across browser disconnects. Whitespace keeps proxies alive.
    store = request.app.state.store
    # Never wait on a detached browser. Leave room for ready and prompt
    # packets even when the live text buffer is full. The Worker owns history.
    preview = deque(maxlen=256)
    job = asyncio.create_task(exchange(store, user["uid"], body, "send", preview))
    jobs = store.signals.native_jobs
    jobs.add(job)

    def done(t):
        jobs.discard(t)
        if not t.cancelled():
            t.exception()

    job.add_done_callback(done)

    async def stream():
        while not job.done():
            await asyncio.wait([job], timeout=0.2)
            while preview:
                yield json.dumps(preview.popleft()) + "\n"
            if not job.done():
                yield "\n"
        try:
            yield json.dumps(job.result()) + "\n"
        except (PermissionError, ValueError) as e:
            yield json.dumps({"error": str(e) or "资源不可用"}) + "\n"

    return StreamingResponse(
        stream(), media_type="application/x-ndjson", headers={"X-Accel-Buffering": "no"}
    )


@router.post("/preview")
async def preview(request: Request, user: User, body: Preview):
    result = await exchange(request.app.state.store, user["uid"], body, "preview")
    # Apply the same split-credential protection as the initial response.
    stream = StreamFilter()
    for question in result.get("questions", []):
        for part in question["replies"]:
            if part["kind"] == "text":
                part["content"] = stream.text(part["content"])
    return result


@router.post("/steer")
async def steer(request: Request, user: User, body: Steer):
    result = await exchange(request.app.state.store, user["uid"], body, "steer")
    if not result.get("accepted"):
        raise ValueError("追加消息未确认，请核对原生会话")
    return {"accepted": True}


@router.post("/answer")
async def answer(request: Request, user: User, body: Answer):
    result = await exchange(request.app.state.store, user["uid"], body, "answer")
    if not result.get("accepted"):
        raise ValueError("请求已失效，请核对当前会话")
    with request.app.state.store.session() as db:
        db.execute(
            """UPDATE native_permits SET prompt=NULL WHERE id=%s AND owner_id=%s
                      AND prompt->>'token'=%s""",
            (body.client_id, user["uid"], body.token),
        )
    return {"accepted": True}


@router.post("/continue")
def dismiss_reminder(request: Request, user: User, body: Control):
    # Acknowledging the reminder never sends input to the CLI.
    with request.app.state.store.session() as db:
        _, link = target(db, user["uid"], body)
        if not db.execute(
            """UPDATE native_permits SET remind_after=NULL
               WHERE id=%s AND owner_id=%s AND directory_id=%s AND agent_id=%s AND link=%s
                 AND sent AND NOT uncertain AND NOT stopping AND expires IS NULL
               RETURNING id""",
            (body.client_id, user["uid"], body.directory_id, body.agent_id, link),
        ).fetchone():
            raise PermissionError
    return {"continued": True}


@router.post("/stop")
async def stop(request: Request, user: User, body: Stop):
    store = request.app.state.store
    with store.session() as db:
        d, link = target(db, user["uid"], body)
        row = db.execute(
            """UPDATE native_permits SET stopping=true WHERE id=%s AND directory_id=%s AND agent_id=%s
            AND link=%s AND (owner_id=%s OR %s)
            AND (NOT %s OR (sent AND expires IS NULL AND remind_after IS NOT NULL
                            AND NOT uncertain AND NOT stopping))
            RETURNING id""",
            (
                body.client_id,
                body.directory_id,
                body.agent_id,
                link,
                user["uid"],
                d["role"] == "admin" and not body.from_reminder,
                body.from_reminder,
            ),
        ).fetchone()
        if row is None:
            # A stale tab must not override a previous choice to continue.
            if body.from_reminder:
                return {"requested": False}
            raise PermissionError
    await store.signals.relay.deliver(
        store, d["route"], {"type": "native_stop", "id": str(body.client_id)}
    )
    return {"requested": True}


@router.post("/confirm")
def confirm(request: Request, user: User, body: Control):
    with request.app.state.store.session() as db:
        row = db.execute(
            """DELETE FROM native_permits p WHERE id=%s AND directory_id=%s AND agent_id=%s
            AND (uncertain OR expires<now() OR NOT EXISTS(SELECT FROM worker_links l WHERE l.session=p.link))
            AND (owner_id=%s OR %s) RETURNING host_id""",
            (
                body.client_id,
                body.directory_id,
                body.agent_id,
                user["uid"],
                user["role"] == "admin",
            ),
        ).fetchone()
        if not row:
            raise PermissionError
        audit(
            db,
            user,
            "native.confirm",
            row["host_id"],
            {
                "request": str(body.client_id),
                "directory_id": body.directory_id,
                "agent_id": body.agent_id,
            },
        )
        return {"confirmed": True}
