"""Authenticated outbound Worker links. A short-lived Postgres mailbox routes
across ASGI processes. Sent requests are never replayed on reconnect.
"""

import asyncio
import os
import secrets
from uuid import uuid4

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from psycopg.types.json import Jsonb

from .resources import scrub

router = APIRouter()


class WorkerChannel:
    config_error = None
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
            row = db.execute(
                """INSERT INTO worker_requests(session,run_id,epoch,payload)
                SELECT w.session,r.id,r.epoch,%s FROM worker_links w JOIN task_runs r ON r.host_id=w.host_id
                WHERE r.id=%s AND r.epoch=%s AND r.worker=%s AND r.state='running'
                AND r.expires>clock_timestamp() AND w.heartbeat>now()-interval '20 seconds'
                RETURNING id""",
                (
                    Jsonb(payload),
                    self.lease["id"],
                    self.lease["epoch"],
                    self.lease["worker"],
                ),
            ).fetchone()
            if not row:
                raise ValueError("Worker 未连接")
            return row["id"]

    def receive(self, key, delete=False):
        with self.store.session() as db:
            if delete:
                db.execute("DELETE FROM worker_requests WHERE id=%s", (key,))
                return
            row = db.execute(
                "SELECT response FROM worker_requests WHERE id=%s", (key,)
            ).fetchone()
            if not row:
                raise ValueError("Worker 已断线，结果未知")
            return row["response"]

    async def chat(self, prompt, schema):
        key = await asyncio.to_thread(
            self.send,
            {
                "prompt": prompt,
                "schema": schema,
                "model": self.model,
                "directory": self.directory,
            },
        )
        try:
            async with asyncio.timeout(200):
                while True:
                    await asyncio.sleep(0.15)
                    result = await asyncio.to_thread(self.receive, key)
                    if result:
                        if result.get("error"):
                            raise ValueError("Worker 执行失败，请检查本地 CLI")
                        return result["output"]
        except TimeoutError:
            raise ValueError("Worker 请求超时") from None
        finally:
            await asyncio.to_thread(self.receive, key, True)


class Link:
    def __init__(self, store, host):
        self.store = store
        self.host = host
        self.session = uuid4().hex

    def attach(self, auth):
        with self.store.session() as db:
            row = db.execute(
                "SELECT config FROM hosts WHERE id=%s FOR UPDATE", (self.host,)
            ).fetchone()
            if not row:
                return False
            cfg = row["config"]
            token = os.getenv("LUMINE_RESOURCE_" + cfg["reference"] + "_TOKEN", "")
            if (
                cfg["transport"] != "worker"
                or cfg["archived"]
                or not cfg["enabled"]
                or len(token) < 32
                or not secrets.compare_digest(
                    auth.encode(), ("Bearer " + token).encode()
                )
            ):
                return False
            db.execute("DELETE FROM worker_links WHERE host_id=%s", (self.host,))
            db.execute(
                "INSERT INTO worker_links(host_id,session,heartbeat) VALUES(%s,%s,now())",
                (self.host, self.session),
            )
            return True

    def detach(self):
        with self.store.session() as db:
            db.execute("SELECT 1 FROM hosts WHERE id=%s FOR UPDATE", (self.host,))
            if db.execute(
                "DELETE FROM worker_links WHERE session=%s", (self.session,)
            ).rowcount:
                db.execute(
                    """UPDATE hosts SET health='{"online":false,"error":"Worker 已断线"}',
                    checked_at=now() WHERE id=%s""",
                    (self.host,),
                )

    def accept(self, msg):
        with self.store.session() as db:
            if msg["type"] == "health":
                data = msg["data"]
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
                        "latency",
                    )
                    if k in data
                }
                health.update(online=True)
                if not health.get("version"):
                    health["error"] = "未检测到 Codex CLI"
                db.execute(
                    """UPDATE hosts SET health=%s,last_success=now(),checked_at=now()
                    WHERE id=%s AND EXISTS(SELECT 1 FROM worker_links WHERE session=%s)""",
                    (Jsonb(health), self.host, self.session),
                )
                db.execute(
                    "UPDATE worker_links SET heartbeat=now() WHERE session=%s",
                    (self.session,),
                )
            elif msg["type"] == "result":
                output = msg.get("output")
                valid = (
                    isinstance(output, list)
                    and len(output) == 3
                    and all(isinstance(v, str) and v.strip() for v in output)
                )
                result = {"output": scrub(output)} if valid else {"error": True}
                db.execute(
                    """UPDATE worker_requests SET response=%s,payload=NULL
                    WHERE session=%s AND id=%s AND sent AND response IS NULL""",
                    (Jsonb(result), self.session, msg["id"]),
                )

    def outgoing(self):
        with self.store.session() as db:
            if not db.execute(
                """SELECT 1 FROM worker_links WHERE session=%s
                AND heartbeat>now()-interval '25 seconds'""",
                (self.session,),
            ).fetchone():
                return None
            refresh = db.execute(
                """UPDATE worker_links SET refresh=false WHERE session=%s AND refresh""",
                (self.session,),
            ).rowcount
            rows = db.execute(
                """SELECT q.id,q.sent,q.payload FROM worker_requests q JOIN task_runs r ON r.id=q.run_id
                WHERE q.session=%s AND q.response IS NULL AND q.epoch=r.epoch AND r.expires>clock_timestamp()
                AND r.deadline>clock_timestamp() AND r.state='running' FOR UPDATE OF q""",
                (self.session,),
            ).fetchall()
            ids = [r["id"] for r in rows if not r["sent"]]
            if ids:
                db.execute(
                    "UPDATE worker_requests SET sent=true,payload=NULL WHERE id=ANY(%s)",
                    (ids,),
                )
            return rows, refresh


@router.websocket("/api/worker/{host}")
async def worker(socket: WebSocket, host: int):
    link = Link(socket.app.state.store, host)
    if not await asyncio.to_thread(
        link.attach, socket.headers.get("authorization", "")
    ):
        await socket.close(code=1008)
        return

    async def incoming():
        while True:
            await asyncio.to_thread(link.accept, await socket.receive_json())

    async def outgoing():
        active = set()
        while True:
            rows = await asyncio.to_thread(link.outgoing)
            if rows is None:
                await socket.close()
                return
            rows, refresh = rows
            if refresh:
                await socket.send_json({"type": "probe"})
            current = {r["id"] for r in rows}
            for key in active - current:
                await socket.send_json({"type": "cancel", "id": key})
            for row in rows:
                if not row["sent"]:
                    await socket.send_json(
                        {"type": "call", "id": row["id"], "payload": row["payload"]}
                    )
            active = current
            await asyncio.sleep(0.2)

    jobs = []
    try:
        await socket.accept()
        jobs = [asyncio.create_task(c()) for c in (incoming, outgoing)]
        done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
        for j in done:
            if exc := j.exception():
                print("连接结束", type(exc).__name__, flush=True)
    except WebSocketDisconnect:
        pass
    finally:
        for j in jobs:
            j.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        await asyncio.to_thread(link.detach)
