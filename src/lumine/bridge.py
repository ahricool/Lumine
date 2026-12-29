"""Authenticated outbound Worker links. A short-lived Postgres mailbox routes
across ASGI processes. Sent requests are never replayed on reconnect.
"""

import asyncio
import os
import re
import secrets
from collections import defaultdict
from contextlib import suppress
from uuid import uuid4

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from psycopg.types.json import Jsonb

from . import chat_stream, native, projects
from .provision import in_use, token_hash
from .resources import ensure_engines, scrub
from .runtime import receipt
from .signals import notify
from .store import event
from .transport import DeliveryUnknown

router = APIRouter()


class WorkerChannel:
    config_error = None
    worker_channel = True
    directory = ""
    model = ""

    def __init__(self, store, lease, host=None):
        self.store = store
        self.lease = lease
        self.host = host

    async def probe(self, directories):
        key = self.host

        def probe_link(start=False):
            with self.store.session() as db:
                if start:
                    notify(db, f"host:{key}")
                    return db.execute(
                        "UPDATE worker_links SET refresh=true WHERE host_id=%s RETURNING heartbeat",
                        (key,),
                    ).fetchone()
                return db.execute(
                    "SELECT health,checked_at FROM hosts WHERE id=%s", (key,)
                ).fetchone()

        sent = await asyncio.to_thread(probe_link, True)
        if sent:
            for _ in range(50):
                await asyncio.sleep(0.2)
                result = await asyncio.to_thread(probe_link)
                if result["checked_at"] and result["checked_at"] > sent["heartbeat"]:
                    return result["health"]
        return {"online": False, "error": "Worker 未响应"}

    def send(self, payload):
        with self.store.session() as db:
            req = self.lease.get("requirements") or {}
            engine = self.lease["snapshot"]["agent"].get("engine", "codex")
            payload["engine"] = engine
            payload["native_rsi"] = req.get("mode") == "rsi"
            if req.get("directory_id"):
                try:
                    # Agent.directory is only a scratch root for standalone text calls.
                    payload["directory"] = None
                    payload["project"] = projects.verify(
                        db, self.lease["owner_id"], req
                    )
                except PermissionError:
                    raise ValueError("目录或 Agent 授权已撤销") from None
            row = db.execute(
                """INSERT INTO worker_requests(session,run_id,epoch,payload,call_id)
                SELECT w.session,r.id,r.epoch,%s,%s FROM worker_links w JOIN task_runs r ON r.host_id=w.host_id
                WHERE r.id=%s AND r.epoch=%s AND r.worker=%s AND r.state='running'
                AND (NOT %s OR split_part(w.version,'.',2)::int>=6)
                AND (%s='codex' OR split_part(w.version,'.',2)::int>=3)
                AND r.expires>clock_timestamp() AND w.protocol=2 AND w.heartbeat>now()-interval '20 seconds'
                RETURNING id""",
                (
                    Jsonb(payload),
                    receipt.get().call_id,
                    self.lease["id"],
                    self.lease["epoch"],
                    self.lease["worker"],
                    payload["native_rsi"],
                    engine,
                ),
            ).fetchone()
            if not row:
                raise ValueError("Worker 未连接")
            notify(db, f"host:{self.lease['host_id']}")
            return row["id"]

    def receive(self, key, delete=False):
        with self.store.session() as db:
            if delete:
                # Preserve explicit stops across a disconnect until the Worker
                # replies or the scheduler retires the expired mailbox.
                db.execute(
                    """DELETE FROM worker_requests q WHERE id=%s AND NOT
                       (sent AND cancelling AND response IS NULL AND EXISTS(
                        SELECT FROM worker_links w WHERE w.session=q.session AND w.instance IS NOT NULL))""",
                    (key,),
                )
                return
            row = db.execute(
                "SELECT response FROM worker_requests WHERE id=%s", (key,)
            ).fetchone()
            if not row:
                raise DeliveryUnknown("Worker 已断线，结果未知")
            return row["response"]

    def cancel(self, key):
        with self.store.session() as db:
            row = db.execute(
                """UPDATE worker_requests SET cancelling=true,payload=NULL
                WHERE id=%s RETURNING sent""",
                (key,),
            ).fetchone()
            notify(db, f"host:{self.lease['host_id']}")
            return row and not row["sent"]

    async def chat(self, prompt, schema):
        key = await asyncio.to_thread(
            self.send,
            {
                "prompt": prompt,
                "schema": schema,
                "model": self.model,
                "directory": self.directory,
                "timeout": self.lease["snapshot"]["seconds"],
            },
        )
        try:
            async with asyncio.timeout(self.lease["snapshot"]["seconds"] + 10):
                while True:
                    await self.store.signals.wait(f"response:{key}", 0.65)
                    result = await asyncio.to_thread(self.receive, key)
                    if result:
                        if result.get("cancelled"):
                            receipt.get().cancelled = True
                            raise ValueError("Worker 已确认终止")
                        if result.get("unknown"):
                            raise DeliveryUnknown("Worker 结果未知")
                        if result.get("error"):
                            raise ValueError(
                                result.get("reason")
                                or "Worker 执行失败，请检查本地 CLI"
                            )
                        return result["output"]
        except asyncio.CancelledError:
            if self.store.signals.closing:
                # Losing the scheduler does not authorize a remote stop.
                raise
            # Keep the request until the authenticated worker confirms process exit.
            with suppress(ValueError, TimeoutError):
                async with asyncio.timeout(4):
                    if await asyncio.to_thread(self.cancel, key):
                        receipt.get().cancelled = True
                    else:
                        while not (
                            result := await asyncio.to_thread(self.receive, key)
                        ):
                            await asyncio.sleep(0.1)
                        receipt.get().cancelled = bool(result.get("cancelled"))
            raise
        except TimeoutError:
            raise DeliveryUnknown("Worker 请求超时") from None
        finally:
            await asyncio.to_thread(self.receive, key, True)


class Link:
    def __init__(self, store, host):
        self.store = store
        self.host = host
        self.session = uuid4().hex
        self.connection = self.session
        self.pending = None
        self.instance = None
        self.resuming = set()
        self.streams = defaultdict(chat_stream.StreamFilter)
        self.projects = False
        self.multi_cli = False

    def attach(self, auth, protocol, version, revision="", instance=""):
        if str(protocol) != "2" or not re.fullmatch(
            r"2[.]\d{1,5}(?:[.]\d{1,5})?", version
        ):
            return False
        with self.store.session() as db:
            row = db.execute(
                "SELECT config FROM hosts WHERE id=%s FOR UPDATE", (self.host,)
            ).fetchone()
            if not row:
                return False
            cfg = row["config"]
            if (
                cfg["transport"] != "worker"
                or cfg["archived"]
                or not cfg["enabled"]
                or not auth.startswith("Bearer ")
            ):
                return False
            managed = db.execute(
                """SELECT token_hash,pending_hash,target,installed,state
                FROM worker_deployments WHERE host_id=%s FOR UPDATE""",
                (self.host,),
            ).fetchone()
            supplied = auth[7:]
            if managed:
                if not re.fullmatch("[0-9a-f]{40}", revision):
                    return False
                value = token_hash(supplied)
                if secrets.compare_digest(value, managed["pending_hash"] or ""):
                    # A delayed first connection must not displace a live
                    # session after the deployment timed out and work resumed.
                    if revision != managed["target"] or (
                        managed["state"] == "failed" and in_use(db, self.host)
                    ):
                        return False
                    self.pending = value
                elif (
                    not secrets.compare_digest(value, managed["token_hash"] or "")
                    or revision != managed["installed"]
                ):
                    return False
            else:
                token = os.getenv("LUMINE_RESOURCE_" + cfg["reference"] + "_TOKEN", "")
                if len(token) < 32 or not secrets.compare_digest(
                    supplied.encode(), token.encode()
                ):
                    return False
                revision = None
            self.projects = int(version.split(".")[1]) >= 1
            self.multi_cli = int(version.split(".")[1]) >= 3
            if int(version.split(".")[1]) >= 10 and re.fullmatch(
                "[0-9a-f]{64}", instance
            ):
                self.instance = token_hash(instance)
            # Only the same authenticated process may resume its outstanding calls.
            # The socket generation always changes, even when the logical route survives.
            previous = db.execute(
                """SELECT session FROM worker_links WHERE host_id=%s AND instance=%s
                   AND revision IS NOT DISTINCT FROM %s AND version=%s FOR UPDATE""",
                (self.host, self.instance, revision, version),
            ).fetchone()
            if previous:
                self.session = previous["session"]
                # An approval may have been answered just before disconnect.
                # Repopulate the card only from the Worker's outstanding questions.
                self.resuming = {
                    str(row["id"])
                    for row in db.execute(
                        """UPDATE native_permits SET prompt=NULL WHERE link=%s
                           AND sent AND rpc_id IS NOT NULL RETURNING id""",
                        (self.session,),
                    )
                }
                db.execute(
                    "DELETE FROM directory_checks WHERE session=%s", (self.session,)
                )
                db.execute(
                    "UPDATE worker_links SET connection=%s,heartbeat=now() WHERE host_id=%s",
                    (self.connection, self.host),
                )
            else:
                db.execute("DELETE FROM worker_links WHERE host_id=%s", (self.host,))
                db.execute(
                    """INSERT INTO worker_links(host_id,session,heartbeat,protocol,version,revision,instance,connection)
                       VALUES(%s,%s,now(),2,%s,%s,%s,%s)""",
                    (
                        self.host,
                        self.session,
                        version,
                        revision,
                        self.instance,
                        self.connection,
                    ),
                )
            db.execute(
                """UPDATE hosts SET checked_at=NULL,health='{}' WHERE id=%s""",
                (self.host,),
            )
            return True

    def detach(self, reason="Worker 已断线"):
        with self.store.session() as db:
            db.execute("SELECT 1 FROM hosts WHERE id=%s FOR UPDATE", (self.host,))
            if db.execute(
                """UPDATE worker_links SET heartbeat='epoch',connection=NULL
                   WHERE session=%s AND connection=%s""",
                (self.session, self.connection),
            ).rowcount:
                db.execute(
                    """DELETE FROM worker_links w WHERE session=%s AND (instance IS NULL OR
                    (NOT EXISTS(SELECT FROM worker_requests WHERE session=w.session)
                    AND NOT EXISTS(SELECT FROM native_permits WHERE link=w.session AND sent)))""",
                    (self.session,),
                )
                db.execute(
                    """UPDATE hosts SET health='{"online":false,"error":"Worker 已断线"}',
                    checked_at=now(),last_disconnect=%s WHERE id=%s""",
                    (reason, self.host),
                )

    def current(self, db):
        return (
            db.execute(
                "SELECT 1 FROM worker_links WHERE session=%s AND connection=%s FOR SHARE",
                (self.session, self.connection),
            ).fetchone()
            is not None
        )

    def accept(self, msg):
        with self.store.session() as db:
            if msg["type"] == "health":
                # Serialize with attach/detach before checking the current session.
                db.execute("SELECT 1 FROM hosts WHERE id=%s FOR UPDATE", (self.host,))
                if not self.current(db):
                    return
                data = msg["data"]
                # The first heartbeat inventories only calls predating attach.
                # A send lost between dispatch and socket write is never replayed.
                if self.resuming and isinstance(data.get("managed"), list):
                    missing = self.resuming.difference(data["managed"])
                    if missing:
                        db.execute(
                            """UPDATE native_permits SET uncertain=true,prompt=NULL
                            WHERE link=%s AND id=ANY(%s::uuid[])""",
                            (self.session, list(missing)),
                        )
                    self.resuming.clear()
                health = {
                    k: scrub(data[k])
                    for k in (
                        "os",
                        "arch",
                        "cores",
                        "memory",
                        "memory_used",
                        "disk",
                        "disk_used",
                        "cpu",
                        "gpu",
                        "version",
                        "directories",
                        "projects",
                        "latency",
                        "active",
                        "warning",
                    )
                    if k in data
                }
                if not self.projects:
                    health.pop("projects", None)
                health.update(online=True)
                engines = {}
                if self.multi_cli and isinstance(data.get("engines"), dict):
                    engines = {
                        k: v
                        for k, v in data["engines"].items()
                        if k in ("agy", "claude")
                        and isinstance(v, str)
                        and re.fullmatch(r"[0-9][0-9A-Za-z.+-]{0,49}", v)
                    }
                if health.get("version"):
                    engines["codex"] = health["version"]
                health["engines"] = engines
                if not engines:
                    health["error"] = "未检测到支持的 CLI"
                db.execute(
                    """UPDATE hosts SET health=%s,last_success=now(),checked_at=now()
                    WHERE id=%s AND EXISTS(SELECT 1 FROM worker_links WHERE session=%s)""",
                    (Jsonb(health), self.host, self.session),
                )
                current = db.execute(
                    "UPDATE worker_links SET heartbeat=now() WHERE session=%s",
                    (self.session,),
                ).rowcount
                if current and engines:
                    ensure_engines(db, self.host, engines)
                if current and self.pending:
                    db.execute(
                        """UPDATE worker_deployments SET installed=target,
                        token_hash=pending_hash,pending_hash=NULL,state='ready',error=NULL,
                        updated_at=now() WHERE host_id=%s AND pending_hash=%s
                        AND state IN ('deploying','connecting','failed')""",
                        (self.host, self.pending),
                    )
                    self.pending = None
            elif not self.current(db):
                return
            elif msg["type"] == "validated":
                key = msg.get("id")
                if type(key) is not int or not 0 < key < 2**63:
                    return
                path = msg.get("path", "")
                identity = msg.get("identity", "")
                error = msg.get("error") or ""
                if not all(isinstance(v, str) for v in (path, identity, error)):
                    return
                if not error and (
                    not identity or len(identity) > 200 or not path or len(path) > 1024
                ):
                    error = "Worker 未返回有效目录身份，请升级后重试"
                result = {
                    "path": path[:1024],
                    "identity": identity[:200],
                    "error": scrub(error[:300]),
                    "empty": msg.get("empty") is True,
                }
                missing = msg.get("missing")
                if error and isinstance(missing, str) and 0 < len(missing) <= 1024:
                    result["missing"] = missing
                if db.execute(
                    """UPDATE directory_checks SET result=%s WHERE id=%s AND session=%s
                    AND sent AND result IS NULL""",
                    (Jsonb(result), key, self.session),
                ).rowcount:
                    notify(db, f"check:{key}")
            elif msg["type"] in (
                "question",
                "delta",
                "started",
                "result",
                "cancelled",
                "unknown",
                "failed",
            ):
                if not all(
                    type(msg.get(k)) is int and 0 < msg[k] < 2**63
                    for k in ("id", "run_id", "epoch", "call_id")
                ):
                    return
                params = (
                    self.session,
                    msg["id"],
                    msg["run_id"],
                    msg["epoch"],
                    msg["call_id"],
                )
                q = db.execute(
                    """SELECT q.id,q.cancelling,r.state,r.task_id,r.owner_id,r.requirements FROM worker_requests q
                    JOIN task_runs r ON q.run_id=r.id JOIN worker_links w ON q.session=w.session
                    WHERE q.session=%s AND q.id=%s AND q.run_id=%s AND q.epoch=%s AND q.call_id=%s
                    AND q.sent AND q.response IS NULL AND r.epoch=q.epoch AND r.expires>clock_timestamp()
                    AND r.host_id=w.host_id AND r.state IN ('running','pausing','cancelling')
                    FOR UPDATE OF q""",
                    params,
                ).fetchone()
                if not q or msg["type"] not in ("started", "delta"):
                    self.streams.pop(msg["id"], None)
                if not q:
                    if msg["type"] in ("result", "cancelled", "unknown", "failed"):
                        # Cleanup only. Never commit a late result to an expired Run.
                        db.execute(
                            """DELETE FROM worker_requests WHERE session=%s AND id=%s
                           AND run_id=%s AND epoch=%s AND call_id=%s AND cancelling AND response IS NULL""",
                            params,
                        )
                    return
                if msg["type"] == "question":
                    prompt = msg.get("prompt")
                    if (
                        q["state"] != "running"
                        or q["cancelling"]
                        or q["requirements"].get("mode") != "rsi"
                        or not isinstance(prompt, dict)
                        or not re.fullmatch(
                            "[0-9a-f]{32}", str(prompt.get("token", ""))
                        )
                    ):
                        return
                    if db.execute(
                        """UPDATE worker_requests SET payload=%s WHERE id=%s AND payload IS NULL""",
                        (Jsonb({"prompt": scrub(prompt)}), q["id"]),
                    ).rowcount:
                        event(
                            db,
                            dict(q, id=msg["run_id"]),
                            "question",
                            "Agent 等待确认或回答",
                        )
                    return
                if msg["type"] == "delta":
                    chat_stream.delta(db, q, msg, self.streams)
                    return
                if msg["type"] == "started":
                    db.execute(
                        "UPDATE usage_records SET state='running' WHERE id=%s AND state='sent'",
                        (msg["call_id"],),
                    )
                    return
                output = msg.get("output")
                if (
                    msg["type"] == "result"
                    and isinstance(output, list)
                    and len(output) == 3
                    and all(isinstance(v, str) and v.strip() for v in output)
                ):
                    result = {"output": scrub(output)}
                elif msg["type"] == "cancelled" and (
                    q["cancelling"] or q["state"] in ("pausing", "cancelling")
                ):
                    result = {"cancelled": True}
                elif msg["type"] == "failed":
                    result = {"error": True}
                    if isinstance(msg.get("error"), str):
                        result["reason"] = scrub(msg["error"][:300])
                else:
                    result = {"unknown": True}
                notify(db, f"response:{q['id']}")
                db.execute(
                    "UPDATE worker_requests SET response=%s,payload=NULL WHERE id=%s",
                    (Jsonb(result), q["id"]),
                )

    def outgoing(self):
        with self.store.session() as db:
            if not db.execute(
                """SELECT 1 FROM worker_links WHERE session=%s
                AND connection=%s AND heartbeat>now()-interval '25 seconds' FOR UPDATE""",
                (self.session, self.connection),
            ).fetchone():
                return None
            refresh = db.execute(
                """UPDATE worker_links SET refresh=false WHERE session=%s AND refresh""",
                (self.session,),
            ).rowcount
            rows = db.execute(
                """SELECT q.id,q.sent,q.payload,q.call_id,q.run_id,q.epoch,r.owner_id,r.requirements FROM worker_requests q JOIN task_runs r ON r.id=q.run_id
                WHERE q.session=%s AND NOT q.cancelling AND q.response IS NULL AND q.epoch=r.epoch AND r.expires>clock_timestamp()
                AND r.deadline>clock_timestamp() AND r.state='running' FOR UPDATE OF q""",
                (self.session,),
            ).fetchall()
            for row in rows:
                req = row["requirements"]
                answer = (row["payload"] or {}).get("answer") if row["sent"] else None
                if row["sent"] and not answer:
                    continue
                try:
                    if req.get("directory_id"):
                        project = projects.verify(db, row["owner_id"], req)
                        if not answer and row["payload"].get("project") != project:
                            raise PermissionError
                    if answer:
                        db.execute(
                            "UPDATE worker_requests SET payload=NULL WHERE id=%s",
                            (row["id"],),
                        )
                        row["answer"] = answer
                except (PermissionError, ValueError):
                    if answer:
                        db.execute(
                            "UPDATE worker_requests SET cancelling=true,payload=NULL WHERE id=%s",
                            (row["id"],),
                        )
                        continue
                    row["sent"] = True
                    db.execute(
                        """UPDATE worker_requests SET response=%s,payload=NULL WHERE id=%s""",
                        (
                            Jsonb(
                                {
                                    "error": True,
                                    "reason": "目录、Agent 或 Worker 授权不可用，请重新校验",
                                }
                            ),
                            row["id"],
                        ),
                    )
                    notify(db, f"response:{row['id']}")
            ids = [r["id"] for r in rows if not r["sent"]]
            if ids:
                db.execute(
                    "UPDATE worker_requests SET sent=true,payload=NULL WHERE id=ANY(%s)",
                    (ids,),
                )
            checks = db.execute(
                """UPDATE directory_checks SET sent=true WHERE session=%s AND NOT sent
                AND created_at>now()-interval '10 seconds' RETURNING id,path,writable AS write,create_missing""",
                (self.session,),
            ).fetchall()
            stops = []
            if self.instance:
                stops = [
                    {"type": "native_stop", "id": str(r["id"])}
                    for r in db.execute(
                        """SELECT id FROM native_permits WHERE link=%s AND sent AND stopping
                       AND NOT uncertain""",
                        (self.session,),
                    )
                ]
                stops.extend(
                    {"type": "cancel", **r}
                    for r in db.execute(
                        """SELECT id,call_id,run_id,epoch FROM worker_requests
                       WHERE session=%s AND sent AND cancelling AND response IS NULL""",
                        (self.session,),
                    )
                )
            return rows, refresh, checks, stops


@router.websocket("/api/worker/{host}")
async def worker(socket: WebSocket, host: int):
    link = Link(socket.app.state.store, host)
    if not await asyncio.to_thread(
        link.attach,
        socket.headers.get("authorization", ""),
        socket.headers.get("x-lumine-protocol"),
        socket.headers.get("x-lumine-worker", ""),
        socket.headers.get("x-lumine-revision", ""),
        socket.headers.get("x-lumine-instance", ""),
    ):
        await socket.close(code=1008)
        return

    relay = link.store.signals.relay
    queue = relay.routes[link.connection] = asyncio.Queue(128)

    async def native_outgoing():
        while True:
            msg = dict(await queue.get())
            if await asyncio.to_thread(
                native.dispatchable, link.store, link.session, msg, link.connection
            ):
                await socket.send_json(msg)
            else:
                await relay.deliver(
                    link.store,
                    (link.session if msg["op"] == "send" else link.connection)
                    + "."
                    + msg["id"],
                    {"error": "执行授权或连接已变化，请刷新"},
                )

    async def incoming():
        while True:
            msg = await socket.receive_json()
            if msg.get("type") == "native_reply":
                if isinstance(msg.get("data"), dict) and re.fullmatch(
                    "[0-9a-f]{32}", str(msg.get("id"))
                ):
                    data = msg["data"]
                    supervised = link.instance and "client_id" in msg
                    final = "delta" not in data and "prompt" not in data
                    if supervised and (
                        final or data.get("kind") == "ready" or "prompt" in data
                    ):
                        accepted = await asyncio.to_thread(native.record, link, msg)
                        if accepted is None:
                            return
                    else:
                        accepted = True
                    if accepted:
                        route = link.session if supervised else link.connection
                        await relay.deliver(link.store, route + "." + msg["id"], data)
                    if supervised and final:
                        await socket.send_json(
                            {"type": "receipt", "id": msg["client_id"]}
                        )
                continue
            await asyncio.to_thread(link.accept, msg)
            if link.instance and msg["type"] in (
                "result",
                "failed",
                "cancelled",
                "unknown",
            ):
                await socket.send_json({"type": "receipt", "id": msg["id"]})

    async def outgoing():
        active = {}
        while True:
            rows = await asyncio.to_thread(link.outgoing)
            if rows is None:
                await socket.close()
                return
            rows, refresh, checks, stops = rows
            for stop in stops:
                await socket.send_json(stop)
            for check in checks:
                await socket.send_json({"type": "validate", **check})
            if refresh:
                await socket.send_json({"type": "probe"})
            current = {
                r["id"]: {k: r[k] for k in ("id", "call_id", "run_id", "epoch")}
                for r in rows
            }
            if not link.instance:
                for key in active.keys() - current.keys():
                    await socket.send_json({"type": "cancel", **active[key]})
            for row in rows:
                if answer := row.get("answer"):
                    await socket.send_json(
                        {"type": "task_answer", **current[row["id"]], **answer}
                    )
                elif not row["sent"]:
                    await socket.send_json(
                        {
                            "type": "call",
                            **current[row["id"]],
                            "payload": row["payload"],
                        }
                    )
            active = current
            await link.store.signals.wait(f"host:{host}", 1.5)

    jobs = []
    reason = "连接已替换或心跳过期"
    try:
        await socket.accept(
            headers=[(b"x-lumine-supervision", b"1")] if link.instance else []
        )
        jobs = [asyncio.create_task(c()) for c in (incoming, outgoing, native_outgoing)]
        done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
        for j in done:
            if exc := j.exception():
                reason = "连接中断 · " + type(exc).__name__
    except WebSocketDisconnect:
        pass
    finally:
        relay.remove(link.connection)
        for j in jobs:
            j.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        await asyncio.to_thread(link.detach, reason)
