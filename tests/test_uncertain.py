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
