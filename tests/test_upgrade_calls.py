"""Recreate 0002 checkpoint and transport semantics without online credentials."""

import asyncio
import hashlib
import json
import os
from types import SimpleNamespace

import asyncssh
import psycopg
import pytest
from alembic import command
from psycopg.types.json import Json
from test_runner import PARAMS, Fake

from lumine.codex_ssh import CodexSSH
from lumine.engine import start
from lumine.model import Agent
from lumine.runner import Runner
from lumine.store import Store


def codex(monkeypatch):
    monkeypatch.setenv("LUMINE_PROVIDER", "codex")
    monkeypatch.setenv("LUMINE_CODEX_CONCURRENCY", "1")
    monkeypatch.setenv("LLM_CLI_SSH_USERNAME", "test")
    monkeypatch.setenv("LLM_CLI_SSH_PASSWORD", os.urandom(16).hex())
    monkeypatch.setenv(
        "LUMINE_SSH_HOST_KEY",
        asyncssh.generate_private_key("ssh-ed25519").export_public_key().decode(),
    )
    return Agent()


def response(req, model="old-model", provider="original"):
    answer = {
        "Review": '{"score":90,"feedback":"ok"}',
        "Policy": '{"mode":"balanced","first":0,"width":3}',
    }.get((req["schema"] or {}).get("title"), "ok")
    return SimpleNamespace(exit_status=0, stdout=json.dumps([model, provider, answer]))


def online(store):
    with store.connect() as db:
        db.execute(
            """UPDATE hosts SET health='{"online":true,"version":"1.2.3"}', checked_at=now()"""
        )


def legacy(agent, model):
    settings = [
        1,
        agent.name,
        agent.url,
        os.getenv("LUMINE_MODEL_REVISION", ""),
        os.getenv("DRSI_REPLAY_PARALLELISM_PENALTY", "0.05"),
    ]
    if agent.provider == "codex":
        settings.append("codex")
    world = start(None)
    world["nodes"] = [
        {
            "step": 1,
            "round": 1,
            "branch": 0,
            "depth": 1,
            "answer": "prior",
            "feedback": "good",
            "score": 87,
        }
    ]
    task = dict(
        PARAMS,
        id="old",
        model=model,
        signature=hashlib.sha256(json.dumps(settings).encode()).hexdigest(),
        status="已暂停",
        remaining=1,
        history=[],
        world=world,
        error=None,
        calls=2,
        budget=3,
        stage="已保存进度",
    )
    if agent.provider == "codex":
        task["codex_provider"] = "original"
    return task


@pytest.mark.parametrize("revision", ["0002_users", "0003_platform"])
@pytest.mark.parametrize("case", ["same", "model", "provider", "unknown", "api"])
def test_upgrade_checkpoint(empty_dsn, migration, monkeypatch, revision, case):
    agent = Fake() if case == "api" else codex(monkeypatch)
    old = legacy(
        agent,
        "默认模型"
        if case == "unknown"
        else "old-model"
        if case != "api"
        else agent.name,
    )
    command.upgrade(migration, revision)
    with psycopg.connect(empty_dsn) as db:
        db.execute(
            "INSERT INTO tasks(id,owner_id,body) VALUES('old',1,%s)", (Json(old),)
        )
        if revision == "0003_platform":
            db.execute("""INSERT INTO task_runs(task_id,owner_id,state,requirements,priority,ended_at)
                VALUES ('old',1,'paused','{}',0,now())""")
            db.execute("INSERT INTO artifacts(run_id,content) VALUES(1,'prior')")
            db.execute(
                "INSERT INTO usage_records(run_id,operation,model,ended_at) VALUES(1,'evaluate','old-model',now())"
            )
    command.upgrade(migration, "head")
    store = Store(empty_dsn)
    runner = Runner(store, agent)
    online(store)
    seen = []

    async def invoke(self, command, req):
        seen.append(req)
        return response(
            req,
            "changed" if case == "model" else "old-model",
            "other" if case == "provider" else "original",
        )

    monkeypatch.setattr(CodexSSH, "invoke", invoke)
    if case == "unknown":
        assert not runner.compatible(store.get("old"))
        with pytest.raises(ValueError, match="身份"):
            runner.queue.enqueue("old", 1, 1, "resume")
        return
    runner.queue.enqueue("old", 1, 1, "resume")
    asyncio.run(runner.execute(runner.queue.claim()))
    task = store.get("old")
    if case in ("model", "provider"):
        assert task["state"] == "failed" and "已切换" in task["error"]
        assert task["world"]["nodes"] == old["world"]["nodes"]
    else:
        assert task["state"] == "completed", task.get("error")
        assert task["history"][0]["nodes"][0] == old["world"]["nodes"][0]
        if case == "same":
            assert len(seen) == 6 and task["actual_model"] == "old-model"
            assert task["codex_provider"] == "original"
    if revision == "0003_platform":
        with store.connect() as db:
            assert db.execute(
                "select content from artifacts where run_id=1"
            ).fetchone() == ("prior",)
            assert db.execute(
                "select model from usage_records where run_id=1"
            ).fetchone() == ("old-model",)
    monkeypatch.setattr("lumine.runner.EVALUATION_VERSION", 2)
    assert not runner.compatible(task)


def test_legacy_actual_peak_across_runners(dsn, monkeypatch):
    agent = codex(monkeypatch)
    runners = [Runner(Store(dsn), agent), Runner(Store(dsn), Agent())]
    store = runners[0].store
    online(store)
    with store.connect() as db:
        for table in ("agents", "hosts"):
            db.execute(f"""UPDATE {table} SET config=config||'{{"capacity":5}}'""")
    active = peak = 0

    async def invoke(self, command, req):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.06)
        active -= 1
        return response(req)

    monkeypatch.setattr(CodexSSH, "invoke", invoke)

    async def run():
        jobs = []
        for i in range(5):
            runner = runners[i % 2]
            t = runner.create(
                dict(PARAMS, strategy="load", mode="direct" if i else "rsi", budget=3),
                uid=1,
            )
            if not i:
                t["world"] = start(None)
                t["world"]["policy"] = dict(t["world"]["policy"], width=3)
                store.save(t)
            runner.queue.enqueue(t["id"], 1, 1)
            jobs.append(runner.execute(runner.queue.claim()))
        await asyncio.gather(*jobs)

    asyncio.run(run())
    assert peak == 1
    with store.connect() as db:
        assert db.execute(
            "SELECT count(*),sum(calls) FROM task_runs WHERE state='completed'"
        ).fetchone() == (5, 12)
