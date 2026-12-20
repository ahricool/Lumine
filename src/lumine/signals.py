"""Notifications are hints only. The durable queue and event cursor are authoritative."""

import asyncio
import logging
from contextlib import suppress

import psycopg


def notify(db, topic):
    db.execute("SELECT pg_notify('lumine',%s)", (topic,))


class Signals:
    def __init__(self, dsn):
        self.dsn = dsn
        self.waiters = {}
        self.listener = None
        self.pages = {}

    def start(self):
        self.listener = asyncio.create_task(self.listen())

    async def close(self):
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
