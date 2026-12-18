import asyncio

import httpx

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

    async def rewrite(self, world):
        return dict(INITIAL, first=1, width=len(world["rankings"]))


def test_loop_with_checkpoints(tmp_path):
    async def check():
        agent = Fake()
        store = Store(tmp_path / "db")
        runner = Runner(store, agent)
        task = runner.create(PARAMS)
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


def test_api_guard_pause_and_isolation(tmp_path):
    async def check():
        agent = Fake()
        agent.block = True
        app = create_app(tmp_path / "db", agent)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as c,
        ):
            path = "/api/tasks"
            assert (await c.post(path, json=PARAMS)).status_code == 403
            c.headers["X-Lumine"] = "agent"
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


def test_same_name_different_provider_cannot_resume(tmp_path):
    async def check():
        agent = Fake()
        agent.url = "https://first.invalid/v1"
        app = create_app(tmp_path / "db", agent)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test",
                headers={"X-Lumine": "agent"},
            ) as c,
        ):
            task = (await c.post("/api/tasks", json=PARAMS)).json()
            url = f"/api/tasks/{task['id']}"
            assert (await c.post(url + "/run", json={})).status_code == 202
            await c.post(url + "/pause")
            agent.url = "https://second.invalid/v1"
            assert (await c.post(url + "/run", json={})).status_code == 409
            assert "first.invalid" not in (await c.get(url)).text

    asyncio.run(check())


def test_config_isolation_across_restart(tmp_path, monkeypatch):
    monkeypatch.delenv("LUMINE_MODEL_REVISION", raising=False)
    store = Store(tmp_path / "db")
    runner = Runner(store, Fake())
    task = runner.create(PARAMS)
    restored = Runner(store, Fake())
    assert restored.compatible(restored.tasks[task["id"]])
    assert not restored.compatible({"model": task["model"]})
    monkeypatch.setenv("LUMINE_MODEL_REVISION", "changed-weights")
    assert not restored.compatible(task)
    monkeypatch.delenv("LUMINE_MODEL_REVISION")
    monkeypatch.setattr("lumine.runner.EVALUATION_VERSION", 2)
    assert not restored.compatible(task)
