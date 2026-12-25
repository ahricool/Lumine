"""Failures at handoff boundaries must never turn into implicit permission to replay."""

import asyncio
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from test_runner import PARAMS, Fake

from lumine.runner import Runner
from lumine.scheduler import Lost
from lumine.store import Store


def running(dsn):
    runner = Runner(Store(dsn), Fake())
    key = runner.create(PARAMS, uid=1)["id"]
    runner.queue.enqueue(key, 1, 1)
    lease = runner.queue.claim().row
    runner.queue.begin(lease)
    with runner.store.connect() as db:
        db.execute("update task_runs set inflight=1,calls=1")
        db.execute(
            "insert into usage_records(run_id, operation) values(%s,'propose')",
            (lease["id"],),
        )
    return runner, key, lease


def expire(runner):
    with runner.store.connect() as db:
        db.execute(
            "update task_runs set expires=now()-interval '1 second' where worker is not null"
        )
    replicas = [Runner(runner.store, Fake()) for _ in range(2)]
    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(lambda r: r.queue.claim(), replicas)) == [None, None]


@pytest.mark.parametrize("action", ["pause", "cancel", None])
def test_crash_during_control(dsn, action):
    runner, key, lease = running(dsn)
    if action:
        runner.queue.control(key, 1, action)
    expire(runner)
    assert runner.store.get(key)["state"] == "waiting"
    with pytest.raises(Lost):
        runner.queue.finish(lease, "failed", "late")
    for verb in ("run", "retry", "resume"):
        with pytest.raises(ValueError):
            runner.queue.enqueue(key, 1, 1, verb)
    runner.queue.control(key, 1, "cancel")
    for verb in ("retry", "run", "resume", "confirm"):
        with pytest.raises(ValueError):
            runner.queue.enqueue(key, 1, 1, verb)


def test_confirm_has_single_consumer(dsn):
    runner, key, lease = running(dsn)
    expire(runner)
    with pytest.raises(ValueError):
        runner.queue.enqueue(key, 1, 1, "confirm")
    ids = runner.store.get(key)["unresolved"]
    assert ids

    def consume(_):
        try:
            runner.queue.enqueue(key, 1, 1, "confirm", lease["id"], ids)
            return True
        except ValueError:
            return False

    with ThreadPoolExecutor(2) as pool:
        assert sum(pool.map(consume, range(2))) == 1
    with runner.store.connect() as db:
        assert db.execute("select count(*) from task_runs").fetchone() == (2,)
        assert db.execute(
            "select count(*) from audit_logs where action='calls.confirm'"
        ).fetchone() == (1,)


def test_timeout_unconfirmed_late_result(dsn):
    runner, key, lease = running(dsn)
    runner.queue.finish(lease, "timeout", "超时")
    with pytest.raises(Lost):
        runner.queue.finish(lease, "failed", "late")
    assert runner.store.get(key)["unresolved"]
    with pytest.raises(ValueError):
        runner.queue.enqueue(key, 1, 1, "retry")


def test_response_checkpoint_rollback(dsn, monkeypatch):
    runner = Runner(Store(dsn), Fake())
    key = runner.create(PARAMS, uid=1)["id"]
    runner.queue.enqueue(key, 1, 1)

    def outage(*args):
        raise psycopg.OperationalError("unavailable")

    monkeypatch.setattr("lumine.execution.checkpoint", outage)
    asyncio.run(runner.execute(runner.queue.claim()))
    assert runner.store.get(key)["state"] == "waiting"
    assert runner.store.get(key)["unresolved"]
    runner.queue.control(key, 1, "cancel")
    with pytest.raises(ValueError):
        runner.queue.enqueue(key, 1, 1, "run")


def test_result_lost_after_remote_execution(dsn, monkeypatch):
    from test_upgrade_calls import codex, online

    from lumine.codex_ssh import CodexSSH

    runner = Runner(Store(dsn), codex(monkeypatch))
    online(runner.store)
    executed = []

    async def invoke(self, *args):
        executed.append(True)
        raise ConnectionResetError()

    monkeypatch.setattr(CodexSSH, "invoke", invoke)
    key = runner.create(dict(PARAMS, strategy="load", mode="direct"), uid=1)["id"]
    runner.queue.enqueue(key, 1, 1)
    asyncio.run(runner.execute(runner.queue.claim()))
    assert executed == [True]
    task = runner.store.get(key)
    assert task["state"] == "waiting" and task["unresolved"]
    assert not runner.queue.claim()


def test_cannot_abandon_or_confirm_unexpired_run(dsn):
    runner, key, lease = running(dsn)
    with runner.store.connect() as db:
        # Upgrade while a 0003 lease is still present.
        db.execute("UPDATE usage_records SET state='unknown'")
    ids = runner.store.get(key)["unresolved"]
    for action in ("confirm", "abandon"):
        with pytest.raises(ValueError):
            runner.queue.enqueue(key, 1, 1, action, lease["id"], ids)
    assert runner.store.get(key)["state"] == "running"
    expire(runner)
    runner.queue.enqueue(key, 1, 1, "abandon", lease["id"], ids)
    assert runner.store.get(key)["abandoned"]
    with pytest.raises(ValueError):
        runner.queue.enqueue(key, 1, 1, "retry")


def test_gateway_timeout_is_not_proof_of_remote_failure(dsn, monkeypatch):
    import secrets

    import httpx
    from test_upgrade_calls import online

    from lumine.model import Agent

    runner = Runner(
        Store(dsn), Agent(api=("http://127.0.0.1/v1", "model", secrets.token_hex(16)))
    )
    online(runner.store)

    async def timeout(self, url, **kwargs):
        return httpx.Response(504, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.AsyncClient, "post", timeout)
    key = runner.create(dict(PARAMS, strategy="load", mode="direct"), uid=1)["id"]
    runner.queue.enqueue(key, 1, 1)
    asyncio.run(runner.execute(runner.queue.claim()))
    task = runner.store.get(key)
    assert task["state"] == "waiting" and task["unresolved"]
    with pytest.raises(ValueError):
        runner.queue.enqueue(key, 1, 1, "retry")


def test_legacy_limits_are_ignored(dsn):
    from psycopg.types.json import Jsonb

    from lumine.calls import reserve
    from lumine.resources import Host

    runner = Runner(Store(dsn), Fake())
    cfg = Host(
        name="peer",
        reference="PEER",
        runtime="api",
        transport="http",
    )
    with runner.store.connect() as db:
        db.execute(
            "insert into hosts(config) values(%s)",
            (Jsonb(dict(cfg.model_dump(), pool="group", pool_capacity=1)),),
        )
        db.execute(
            """update hosts set config=config||'{"pool":"group","pool_capacity":1,"call_capacity":2}' where id=1"""
        )
    key = runner.create(PARAMS, uid=1)["id"]
    runner.queue.enqueue(key, 1, 1)
    assignment = runner.queue.claim()
    runner.queue.begin(assignment.row)
    with runner.queue.fenced(assignment.row) as (db, row):
        assert not {"pool", "pool_capacity"}.intersection(row["snapshot"]["host"])
        # A pre-upgrade reservation must not block later requests.
        first = reserve(db, row, "propose")
        assert first
        db.execute(
            "UPDATE usage_records SET pool='group',pool_limit=1 WHERE id=%s", (first,)
        )
        assert reserve(db, row, "propose")
        assert reserve(db, row, "propose")


@pytest.mark.parametrize(
    "action,target", [("pause", "paused"), ("cancel", "cancelled")]
)
def test_other_run_can_start_and_stop_while_call_is_unknown(dsn, action, target):
    from lumine.calls import mark_sent, reserve

    runner = Runner(Store(dsn), Fake())
    queue = runner.queue
    with runner.store.connect() as db:
        db.execute("""update hosts set config=config||'{"call_capacity":1}'""")

    def start():
        key = runner.create(PARAMS, uid=1)["id"]
        queue.enqueue(key, 1, 1)
        return key, queue.claim()

    key, original = start()
    assert queue.begin(original.row)
    with queue.fenced(original.row) as (db, row):
        usage = reserve(db, row, "propose")
        mark_sent(db, row, usage)
    expire(runner)
    assert runner.store.get(key)["unresolved"] == [usage]

    async def attempt():
        runner.agent.block = True
        other, lease = start()
        job = asyncio.create_task(runner.execute(lease))
        async with asyncio.timeout(5):
            while True:
                with runner.store.connect() as db:
                    if db.execute(
                        "select 1 from task_runs where task_id=%s and calls>0",
                        (other,),
                    ).fetchone():
                        break
                await asyncio.sleep(0.05)
            queue.control(other, 1, action)
            await job
        assert runner.store.get(other)["state"] == target
        with runner.store.connect() as db:
            assert db.execute(
                "select state,stopped from usage_records where id=%s", (usage,)
            ).fetchall() == [("unknown", False)]
        queue.enqueue(key, 1, 1, "abandon", original.row["id"], [usage])
        with runner.store.connect() as db:
            assert db.execute(
                "select state,stopped from usage_records where id=%s", (usage,)
            ).fetchall() == [("abandoned", True)]

    asyncio.run(attempt())
