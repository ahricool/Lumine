import asyncio

import httpx
import psycopg
import pytest

from lumine.api import create_app
from lumine.engine import INITIAL
from lumine.model import ModelError, Review, Truncated
from lumine.runner import Runner
from lumine.store import Store

PARAMS = {
    "title": "Test",
    "goal": "write",
    "criteria": "brief",
    "budget": 5,
    "required": ["ok"],
    "max_chars": 5,
}


class Fake:
    provider = "api"
    config_error = None
    name = "test"
    url = "https://first.invalid/v1"
    fail = False
    block = False

    def __init__(self):
        self.parents = []

    async def propose(self, task, branch, parent):
        if self.block:
            await asyncio.Event().wait()
        self.parents.append(parent)
        if branch == 2:
            raise Truncated("incomplete")
        return "too long" if branch == 0 else "ok"

    async def evaluate(self, task, answer):
        if self.fail:
            raise ModelError("failed")
        return Review(score=100, feedback="shorten")

    async def rewrite(self, task):
        world = task["world"]
        return dict(INITIAL, first=1, width=len(world["rankings"]))


def test_loop_with_checkpoints(dsn):
    async def check():
        agent = Fake()
        store = Store(dsn)
        runner = Runner(store, agent)
        task = runner.create(PARAMS, uid=1)
        agent.fail = True
        runner.launch(task, 2)
        await runner.jobs[task["id"]]
        assert task["status"] == "失败"
        assert task["history"] == []
        assert len(agent.parents) == 2
        agent.fail = False
        runner = Runner(store, agent)
        task = runner.tasks[task["id"]]
        runner.launch(task, 2)
        await runner.jobs[task["id"]]
        first, second = task["history"]
        assert task["status"] == "已完成"
        assert len(agent.parents) == 10
        assert first["nodes"][0]["score"] == 0
        assert first["nodes"][0]["model_score"] == 100
        assert first["nodes"][2]["truncated"]
        assert first["best"]["answer"] == "ok"
        assert first["replay_score"] > first["previous_score"]
        assert first["next_policy"] == second["policy"]
        assert second["nodes"][0]["branch"] == 1
        assert agent.parents[5] == first["best"]
        assert second["best"] == first["best"]
        assert all(r["scored"] == 2 for r in second["rankings"])
        assert store.load()[task["id"]] == task

    asyncio.run(check())


def test_api_guard_pause_and_isolation(dsn, sign_in):
    async def check():
        agent = Fake()
        agent.block = True
        app = create_app(dsn, agent)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as c,
        ):
            path = "/api/tasks"
            assert (await c.post(path, json=PARAMS)).status_code == 403
            c.headers["X-Lumine"] = "agent"
            await sign_in(c)
            assert (await c.post(path, json=dict(PARAMS, budget=20))).status_code == 422
            a, b = [(await c.post(path, json=PARAMS)).json()["id"] for _ in range(2)]
            assert a != b
            url = f"{path}/{a}"
            assert (await c.post(url + "/run", json={"rounds": 0})).status_code == 422
            assert (await c.post(url + "/run", json={"rounds": 2})).status_code == 202
            assert (await c.post(url + "/run", json={})).status_code == 409
            assert (await c.post(url + "/pause")).json()["status"] == "已暂停"
            assert (await c.get(f"{path}/{b}")).json()["status"] == "待运行"
            agent.name = "different"
            assert (await c.post(url + "/run", json={})).status_code == 409

    asyncio.run(check())


def test_same_name_different_provider_cannot_resume(dsn, sign_in):
    async def check():
        agent = Fake()
        agent.url = "https://first.invalid/v1"
        app = create_app(dsn, agent)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test",
                headers={"X-Lumine": "agent"},
            ) as c,
        ):
            await sign_in(c)
            task = (await c.post("/api/tasks", json=PARAMS)).json()
            url = f"/api/tasks/{task['id']}"
            assert (await c.post(url + "/run", json={})).status_code == 202
            await c.post(url + "/pause")
            agent.url = "https://second.invalid/v1"
            assert (await c.post(url + "/run", json={})).status_code == 409
            assert "first.invalid" not in (await c.get(url)).text

    asyncio.run(check())


def test_config_isolation_across_restart(dsn, monkeypatch):
    monkeypatch.delenv("LUMINE_MODEL_REVISION", raising=False)
    store = Store(dsn)
    runner = Runner(store, Fake())
    task = runner.create(PARAMS, uid=1)
    restored = Runner(store, Fake())
    assert restored.compatible(restored.tasks[task["id"]])
    assert not restored.compatible({"model": task["model"]})
    monkeypatch.setenv("LUMINE_MODEL_REVISION", "changed-weights")
    assert not restored.compatible(task)
    monkeypatch.delenv("LUMINE_MODEL_REVISION")
    monkeypatch.setattr("lumine.runner.EVALUATION_VERSION", 2)
    assert not restored.compatible(task)


def test_launch_can_retry_after_database_recovery(dsn, sign_in):
    async def check():
        agent = Fake()
        agent.block = True
        app = create_app(dsn, agent)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
                base_url="http://test",
                headers={"X-Lumine": "agent"},
            ) as client,
        ):
            await sign_in(client)
            task = (await client.post("/api/tasks", json=PARAMS)).json()
            path = "/api/tasks/" + task["id"]
            with psycopg.connect(dsn, autocommit=True) as db:
                db.execute("ALTER TABLE tasks RENAME TO unavailable")
                blocked = await client.post(path + "/run", json={})
                assert (await client.get(path)).status_code == 503
                health = await client.get("/api/health")
                db.execute("ALTER TABLE unavailable RENAME TO tasks")
            status = (await client.get(path)).json()["status"]
            result = await client.post(path + "/run", json={})
            assert (blocked.status_code, status, result.status_code) == (
                503,
                "待运行",
                202,
            )
            assert health.status_code == 503
            assert (await client.get("/api/health")).status_code == 200
            await client.post(path + "/pause")

    asyncio.run(check())


def test_failed_pause_does_not_claim_progress_was_saved(dsn):
    async def check():
        agent = Fake()
        agent.block = True
        runner = Runner(Store(dsn), agent)
        task = runner.create(PARAMS, uid=1)
        runner.launch(task, 1)
        await asyncio.sleep(0)
        with psycopg.connect(dsn, autocommit=True) as db:
            db.execute("ALTER TABLE tasks RENAME TO unavailable")
            with pytest.raises(psycopg.Error):
                await runner.pause(task)
            assert task["stage"] == "保存失败"
            assert task["status"] == "失败"
            db.execute("ALTER TABLE unavailable RENAME TO tasks")
        # The failed pause cannot revoke a durable run. Retry the control action,
        # and make sure the old job cannot be duplicated during recovery.
        with pytest.raises(ValueError):
            runner.launch(task, 1)
        await runner.pause(task)
        runner.launch(task, 1)
        await runner.pause(task)
        assert runner.store.load()[task["id"]]["status"] == "已暂停"

    asyncio.run(check())
