"""Notifications are hints only. The durable queue and event cursor are authoritative."""

import asyncio
import json
import logging
from contextlib import suppress

import psycopg

MAX_RELAY_SIZE = 4_000_000


class PacketTooLarge(ValueError):
    """The message cannot be delivered and has not been sent."""


def check_worker_packet(packet):
    # Match Starlette send_json and the existing worker.py WebSocket max_size.
    payload = json.dumps(packet, ensure_ascii=False, separators=(",", ":"))
    if len(payload.encode()) > 4 * 1024**2:
        raise PacketTooLarge("消息超过 Worker 传输容量，请分段发送")


def notify(db, topic):
    db.execute("SELECT pg_notify('lumine',%s)", (topic,))


class Signals:
    def __init__(self, dsn):
        self.dsn = dsn
        self.waiters = {}
        self.listener = None
        self.pages = {}
        self.relay = Relay()
        self.native_jobs = set()
        self.closing = False

    def start(self):
        self.listener = asyncio.create_task(self.listen())

    async def close(self):
        for job in list(self.native_jobs):
            job.cancel()
        await asyncio.gather(*self.native_jobs, return_exceptions=True)
        if self.listener:
            self.listener.cancel()
            await asyncio.gather(self.listener, return_exceptions=True)

    async def listen(self):
        while True:
            try:
                async with await psycopg.AsyncConnection.connect(
                    self.dsn, autocommit=True, connect_timeout=4
                ) as db:
                    await db.execute("LISTEN lumine")
                    async for n in db.notifies():
                        if n.payload.startswith("rpc:"):
                            self.relay.feed(n.payload)
                            continue
                        for event in self.waiters.get(n.payload, ()):
                            event.set()
            except (OSError, psycopg.Error):
                logging.getLogger(__name__).warning("数据库通知断开，使用轮询并重连")
                await asyncio.sleep(3)

    async def wait(self, topic, seconds):
        event = asyncio.Event()
        bucket = self.waiters.setdefault(topic, set())
        bucket.add(event)
        try:
            with suppress(TimeoutError):
                await asyncio.wait_for(event.wait(), seconds)
        finally:
            bucket.remove(event)
            if not bucket:
                self.waiters.pop(topic, None)

    async def page(self, uid, cursor, read):
        # Concurrent tabs at one cursor share a query, never across accounts.
        key = (uid, cursor)
        future = self.pages.get(key)
        if not future:
            future = asyncio.create_task(asyncio.to_thread(read, cursor))
            self.pages[key] = future
            future.add_done_callback(lambda _: self.pages.pop(key, None))
        return await asyncio.shield(future)


class Relay:
    """Ephemeral RPC. Deliver locally or fan out encrypted, ordered NOTIFY fragments.

    No durable inbox or replay. Only the process holding the addressed live
    socket or request accepts a message. A lost reply is an unknown outcome.
    """

    def __init__(self):
        import base64
        import hashlib
        import os

        from cryptography.fernet import Fernet

        self.routes = {}
        self.fragments = {}
        key = os.getenv("SECRET_KEY") or os.urandom(32).hex()
        self.cipher = Fernet(
            base64.urlsafe_b64encode(
                hashlib.sha256(("native-rpc/" + key).encode()).digest()
            )
        )

    async def deliver(self, store, address, data, *, to_worker=False):
        from uuid import uuid4

        if address in self.routes:
            if to_worker:
                check_worker_packet(data)
            self.routes[address].put_nowait(data)
            return
        encoded = self.cipher.encrypt(
            json.dumps([address, data], ensure_ascii=False).encode()
        ).decode()
        if to_worker and len(encoded) > MAX_RELAY_SIZE:
            raise PacketTooLarge("消息超过控制中心转发容量，请分段发送")
        prefix = f"rpc:{address}:{uuid4().hex}:"

        def send():
            with store.session() as db:
                for i in range(0, len(encoded), 7400):
                    notify(
                        db,
                        prefix
                        + str(i)
                        + ":"
                        + str(len(encoded))
                        + ":"
                        + encoded[i : i + 7400],
                    )

        await asyncio.to_thread(send)

    def feed(self, payload):
        from cryptography.fernet import InvalidToken

        try:
            _, address, key, start, total, part = payload.split(":", 5)
            if address not in self.routes or int(total) > MAX_RELAY_SIZE:
                return
            if start == "0":
                self.fragments[address] = (key, "")
            current, body = self.fragments.get(address, (None, ""))
            if current != key or len(body) != int(start):
                return
            body += part
            if len(body) == int(total):
                self.fragments.pop(address, None)
                destination, data = json.loads(
                    self.cipher.decrypt(body.encode(), ttl=30)
                )
                if address == destination:
                    self.routes[address].put_nowait(data)
            else:
                self.fragments[address] = (key, body)
        except (InvalidToken, ValueError, asyncio.QueueFull):
            return

    def remove(self, address):
        self.routes.pop(address, None)
        self.fragments.pop(address, None)
