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


@pytest.mark.parametrize("state", ["cancelled", "queued"])
def test_0003_pending_delivery_is_not_redispatched(empty_dsn, migration, state):
    from psycopg.types.json import Jsonb

    from lumine.resources import defaults

    command.upgrade(migration, "0003_platform")
    agent = Fake()
    old = legacy(agent, agent.name)
    h, a = defaults(agent)
    for k in ("call_capacity", "pool_capacity", "pool"):
        h.pop(k)
    h["capacity"] = 5
    h["tags"] = ["old"]
    req = dict.fromkeys(
        (
            "strategy",
            "tags",
            "host_id",
            "agent_id",
            "workspace_id",
            "runtime",
            "seconds",
            "call_limit",
            "model_filter",
            "mode",
        )
    )
    req["agent_id"] = 1
    snap = {"host": h, "agent": a, "calls": 5, "seconds": 300}
    with psycopg.connect(empty_dsn) as db:
        db.execute(
            "INSERT INTO tasks(id,owner_id,body) VALUES('old',1,%s)", (Json(old),)
        )
        db.execute("INSERT INTO hosts(config) VALUES (%s)", (Jsonb(h),))
        db.execute("INSERT INTO agents(host_id,config) VALUES (1,%s)", (Jsonb(a),))
        db.execute("UPDATE scheduler_settings SET default_agent=1")
        db.execute(
            """INSERT INTO task_runs(task_id,owner_id,state,requirements,priority,host_id,agent_id,snapshot,inflight,calls,epoch,ended_at)
           VALUES('old',1,%s,%s,0,1,1,%s,1,2,3,CASE WHEN %s THEN now() END)""",
            (state, Jsonb(req), Jsonb(snap), state == "cancelled"),
        )
        db.execute(
            "INSERT INTO run_allocations(run_id,epoch,host_id,agent_id,snapshot) VALUES(1,3,1,1,%s)",
            (Jsonb(snap),),
        )
        db.execute(
            "INSERT INTO usage_records(run_id,operation,model,ended_at,tokens) VALUES(1,'evaluate','old',now(),32),(1,'propose',NULL,NULL,NULL)"
        )
    command.upgrade(migration, "head")
    store = Store(empty_dsn)
    runner = Runner(store, agent)
    assert store.get("old")["unresolved"] == [2]
    assert not runner.queue.claim()
    assert store.get("old")["state"] in ("waiting", "cancelled")
    with pytest.raises(ValueError):
        runner.queue.enqueue("old", 1, 1, "retry")
    with store.connect() as db:
        assert db.execute("SELECT config FROM hosts").fetchone() == (h,)
        assert db.execute("SELECT config FROM agents").fetchone() == (a,)
        assert db.execute("SELECT epoch,snapshot FROM run_allocations").fetchone() == (
            3,
            snap,
        )
        assert db.execute("SELECT sum(tokens) FROM usage_records").fetchone() == (32,)
