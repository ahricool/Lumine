"""Reproduced against 3fbc159 before introducing the durable scheduler."""

import asyncio

import psycopg
import pytest
from test_runner import PARAMS, Fake

from lumine.runner import Runner
from lumine.store import Store


class Gate(Fake):
    def __init__(self):
        super().__init__()
        self.order = []
        self.release = asyncio.Event()

    async def propose(self, task, branch, parent):
        if not branch and not parent:
            self.order.append(task["id"])
        await self.release.wait()
        return await super().propose(task, branch, parent)


async def settle(agent, n):
    for _ in range(50):
        if len(agent.order) >= n:
            break
        await asyncio.sleep(0.02)


def test_parallel_independent_tasks(dsn):
    async def check():
        agent = Gate()
        runner = Runner(Store(dsn), agent)
        for _ in range(2):
            runner.launch(runner.create(PARAMS, uid=1), 1)
        await settle(agent, 2)
        assert len(set(agent.order)) == 2

    asyncio.run(check())


def test_second_startup_leaves_owner_intact(dsn):
    async def check():
        agent = Gate()
        runner = Runner(Store(dsn), agent)
        task = runner.create(PARAMS, uid=1)
        runner.launch(task, 1)
        await settle(agent, 1)
        agent.release.set()
        await asyncio.sleep(0)
        assert Runner(Store(dsn), agent).tasks[task["id"]]["status"] == "运行中"

    asyncio.run(check())


def test_double_start_is_rejected(dsn):
    async def check():
        agent = Gate()
        a = Runner(Store(dsn), agent)
        task = a.create(PARAMS, uid=1)
        b = Runner(Store(dsn), agent)
        copy = b.tasks[task["id"]]
        a.launch(task, 1)
        try:
            b.launch(copy, 1)
        except ValueError:
            pass
        await settle(agent, 2)
        assert agent.order == [task["id"]]
        with pytest.raises(ValueError):
            b.launch(copy, 1)

    asyncio.run(check())


def test_host_identity_is_not_evaluator(dsn):
    agent = Fake()
    agent.provider = "codex"
    agent.url = "ssh-a"
    runner = Runner(Store(dsn), agent)
    task = runner.create(PARAMS, uid=1)
    agent.url = "ssh-b"
    assert runner.compatible(task)


def test_waiting_user_gets_next_free_slot(dsn):
    async def check():
        agent = Gate()
        runner = Runner(Store(dsn), agent)
        with psycopg.connect(dsn) as db:
            db.execute(
                "insert into users(email,username,role) values('b@x','B','user')"
            )
        for _ in range(4):
            runner.launch(runner.create(PARAMS, uid=1), 1)
        await settle(agent, 2)
        before = len(agent.order)
        assert before in (1, 2)
        second = runner.create(PARAMS, uid=2)
        runner.launch(second, 1)
        agent.release.set()
        await asyncio.gather(*list(runner.jobs.values()))
        assert agent.order[before] == second["id"]

    asyncio.run(check())
