"""Regression tests for delivery, cancellation and upgrade boundaries at 474272c."""

import asyncio
import secrets
import time

import httpx
import psycopg
import pytest
from alembic import command
from psycopg.types.json import Json, Jsonb
from test_runner import PARAMS, Fake
from test_upgrade_calls import legacy, online

from lumine.execution import Execution
from lumine.model import Agent
from lumine.resources import defaults
from lumine.runner import Runner
from lumine.store import Store


def test_interrupted_0002(empty_dsn, migration):
    command.upgrade(migration, "0002_users")
    agent = Fake()
    old = legacy(agent, agent.name)
    old.update(status="运行中", stage="在线探索")
    with psycopg.connect(empty_dsn) as db:
        db.execute(
            "insert into tasks(id,owner_id,body) values ('old',1,%s)", (Json(old),)
        )
    command.upgrade(migration, "head")
    runner = Runner(Store(empty_dsn), agent)
    q = runner.queue
    t = runner.store.get("old")
    assert t["state"] == "interrupted"
    q.control("old", 1, "cancel")
    for action in ("retry", "run", "resume", "confirm"):
        with pytest.raises(ValueError):
            q.enqueue("old", 1, 1, action)
    assert not q.claim()
    assert t["unresolved"]
    q.enqueue("old", 1, 1, "confirm", t["run_id"], t["unresolved"])
    assert q.claim().row["id"] != t["run_id"]


def test_out_of_order_0003(empty_dsn, migration):
    command.upgrade(migration, "0003_platform")
    agent = Fake()
    old = legacy(agent, agent.name)
    h, a = defaults(agent)
    with psycopg.connect(empty_dsn) as db:
        db.execute(
            "insert into tasks(id,owner_id,body) values ('old',1,%s)", (Json(old),)
        )
        db.execute("insert into hosts(config) values(%s)", (Jsonb(h),))
        db.execute("insert into agents(host_id,config) values(1,%s)", (Jsonb(a),))
        db.execute(
            """insert into task_runs(task_id,owner_id,state,priority,requirements,epoch,inflight,calls,host_id,agent_id,snapshot,ended_at)
          values('old',1,'waiting',0,'{}',1,1,2,1,1,%s,now())""",
            (Jsonb({"host": h, "agent": a}),),
        )
        db.execute(
            """insert into usage_records(run_id,operation,ended_at,tokens) values(1,'propose',NULL,NULL),(1,'propose',now(),120)"""
        )
    command.upgrade(migration, "head")
    store = Store(empty_dsn)
    assert store.get("old")["unresolved"] == [1]
    with store.connect() as db:
        assert db.execute(
            "SELECT id,state,stopped FROM usage_records ORDER BY id"
        ).fetchall() == [(1, "unknown", False), (2, "legacy", True)]


def test_unknown_on_parallel_rsi(dsn, monkeypatch):
    agent = Agent(api=("http://127.0.0.1/v1", "mock", secrets.token_hex(24)))
    runner = Runner(Store(dsn), agent)
    online(runner.store)
    with runner.store.connect() as db:
        db.execute("""update hosts set config=config||'{"call_capacity":1}'""")
    observed = []

    async def fail(self, url, **kw):
        observed.append(1)
        return httpx.Response(504, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.AsyncClient, "post", fail)
    key = runner.create(dict(PARAMS, mode="rsi", strategy="load", seconds=4), uid=1)[
        "id"
    ]
    runner.queue.enqueue(key, 1, 1)
    start = time.monotonic()
    asyncio.run(runner.execute(runner.queue.claim()))
    t = runner.store.get(key)
    assert t["state"] == "waiting"
    assert 1 <= len(observed) <= len(t["unresolved"]) <= 2
    assert time.monotonic() - start < 4


@pytest.mark.parametrize("ending", ["pause", "expiry", "cancel", "timeout"])
def test_direct_pause_after_checkpoint(dsn, ending):
    calls = []

    class Count(Fake):
        async def direct(self, task):
            calls.append(1)
            return "completed"

    r = Runner(Store(dsn), Count())
    q = r.queue
    key = r.create(dict(PARAMS, mode="direct", strategy="load"), uid=1)["id"]
    q.enqueue(key, 1, 1)
    item = q.claim()
    q.begin(item.row)
    asyncio.run(Execution(q, item).run())
    assert r.store.get(key)["result"] == "completed"
    if ending != "timeout":
        q.control(key, 1, "cancel" if ending == "cancel" else "pause")
    if ending == "expiry":
        with r.store.connect() as db:
            db.execute("UPDATE task_runs SET expires=now()")
        assert not q.claim()
    else:
        q.finish(
            item.row,
            "timeout" if ending == "timeout" else "completed",
            "done",
            item.task,
        )
    if r.store.get(key)["state"] == "paused":
        q.enqueue(key, 1, 1, "resume")
        asyncio.run(r.execute(q.claim()))
    assert len(calls) == 1
    assert r.store.get(key)["state"] == "completed"
    with r.store.connect() as db:
        assert db.execute("select run_id, content from artifacts").fetchall() == [
            (item.row["id"], "completed")
        ]


def test_malformed_transport(dsn, monkeypatch):
    a = Agent(api=("http://127.0.0.1/v1", "mock", secrets.token_hex(24)))
    r = Runner(Store(dsn), a)
    online(r.store)

    async def incomplete(self, url, **kw):
        return httpx.Response(
            200, content=b'{"choices":[', request=httpx.Request("POST", url)
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", incomplete)
    key = r.create(dict(PARAMS, mode="direct", strategy="load"), uid=1)["id"]
    r.queue.enqueue(key, 1, 1)
    asyncio.run(r.execute(r.queue.claim()))
    t = r.store.get(key)
    assert t["state"] == "waiting" and len(t["unresolved"]) == 1
    with pytest.raises(ValueError):
        r.queue.enqueue(key, 1, 1, "retry")


def test_hosts_with_same_ssh_account_have_independent_permits(dsn, monkeypatch):
    import asyncssh
    from test_upgrade_calls import codex, response

    from lumine.codex_ssh import CodexSSH
    from lumine.resources import AgentSpec, Host

    agent = codex(monkeypatch)
    r = Runner(Store(dsn), agent)
    original = agent.ssh.host_key.strip()
    alias = original + " execution-user"
    assert asyncssh.import_public_key(original) == asyncssh.import_public_key(alias)
    monkeypatch.setenv("LUMINE_RESOURCE_OTHER_HOST_KEY", alias)
    monkeypatch.setenv("LUMINE_RESOURCE_OTHER_USERNAME", agent.ssh.username)
    monkeypatch.setenv("LUMINE_RESOURCE_OTHER_PASSWORD", agent.ssh.password)
    with r.store.connect() as db:
        h = Host(
            name="other",
            runtime="codex",
            transport="ssh",
            address=agent.ssh.host,
            reference="OTHER",
            capacity=1,
            call_capacity=1,
        )
        db.execute("insert into hosts(config) values(%s)", (Jsonb(h.model_dump()),))
        db.execute(
            "insert into agents(host_id,config) values(2,%s)",
            (Jsonb(AgentSpec(name="alias", host_id=2).model_dump()),),
        )
    online(r.store)
    active = peak = 0

    async def invoke(self, command, payload):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.25)
        active -= 1
        return response(payload)

    monkeypatch.setattr(CodexSSH, "invoke", invoke)

    async def run():
        items = []
        for i in (1, 2):
            key = r.create(
                dict(PARAMS, mode="direct", strategy="load", agent_id=i), uid=1
            )["id"]
            r.queue.enqueue(key, 1, 1)
            items.append(r.queue.claim())
        await asyncio.gather(*(r.execute(item) for item in items))

    asyncio.run(run())
    assert peak == 2


def test_cancel_parallel_ssh_tracks_both_dispatches(dsn, monkeypatch):
    import asyncssh

    from lumine.codex_ssh import CodexSSH
    from lumine.resources import AgentSpec, Host

    r = Runner(Store(dsn), Fake())
    monkeypatch.setenv("LUMINE_CODEX_CONCURRENCY", "1")
    monkeypatch.setenv(
        "LUMINE_RESOURCE_MORE_HOST_KEY",
        asyncssh.generate_private_key("ssh-ed25519").export_public_key().decode(),
    )
    monkeypatch.setenv("LUMINE_RESOURCE_MORE_USERNAME", "test")
    monkeypatch.setenv("LUMINE_RESOURCE_MORE_PASSWORD", secrets.token_hex(16))
    with r.store.connect() as db:
        h = Host(
            name="more",
            runtime="codex",
            transport="ssh",
            address="127.0.0.1",
            reference="MORE",
            capacity=2,
            call_capacity=2,
        )
        db.execute("insert into hosts(config) values(%s)", (Jsonb(h.model_dump()),))
        db.execute(
            "insert into agents(host_id,config) values(2,%s)",
            (Jsonb(AgentSpec(name="extra", host_id=2).model_dump()),),
        )
    online(r.store)
    actual = []

    async def invoke(self, command, payload):
        actual.append(1)
        await asyncio.Event().wait()

    monkeypatch.setattr(CodexSSH, "invoke", invoke)

    async def run():
        key = r.create(dict(PARAMS, mode="rsi", strategy="load", agent_id=2), uid=1)[
            "id"
        ]
        r.queue.enqueue(key, 1, 1)
        job = asyncio.create_task(r.execute(r.queue.claim()))
        async with asyncio.timeout(5):
            while True:
                with r.store.connect() as db:
                    if (
                        db.execute(
                            "select count(*) from usage_records where state IN ('reserved','sent','running')"
                        ).fetchone()[0]
                        == 2
                        and len(actual) == 2
                    ):
                        break
                await asyncio.sleep(0.04)
            r.queue.control(key, 1, "pause")
            await job
        u = r.store.get(key).get("unresolved", [])
        assert len(u) == len(actual) == 2
        with r.store.connect() as db:
            assert (
                db.execute(
                    "select state,stopped from usage_records order by state"
                ).fetchall()
                == [("unknown", False)] * 2
            )
            assert db.execute("select calls from task_runs").fetchone() == (2,)

    asyncio.run(run())


def test_0004_upgrade_keeps_review_and_recovers_final_checkpoint(empty_dsn, migration):
    command.upgrade(migration, "0004_reliability")
    with psycopg.connect(empty_dsn) as db:
        for name in ("done", "unknown", "confirmed", "draft", "old"):
            task = {
                "id": name,
                "status": "已取消",
                "calls": int(name != "draft"),
                "mode": "direct",
                "remaining": int(name == "old"),
                "result": "saved",
            }
            db.execute(
                "INSERT INTO tasks(id,owner_id,body) VALUES(%s,1,%s)",
                (name, Json(task)),
            )
        for name, state in (
            ("done", "committed"),
            ("unknown", "unknown"),
            ("confirmed", "confirmed"),
        ):
            run = db.execute(
                """INSERT INTO task_runs(task_id,owner_id,state,priority,requirements,inflight,calls,ended_at)
                VALUES(%s,1,'paused',0,'{"mode":"direct"}',%s,1,now()) RETURNING id""",
                (name, int(state == "unknown")),
            ).fetchone()[0]
            db.execute(
                """INSERT INTO usage_records(run_id,operation,state,sent_at,received_at,ended_at,stopped,tokens)
                VALUES(%s,'direct',%s,now(),now(),now(),true,51)""",
                (run, state),
            )
    for target in ("head", "0004_reliability", "head"):
        (command.upgrade if target == "head" else command.downgrade)(migration, target)
    store = Store(empty_dsn)
    assert store.get("done")["state"] == "completed"
    assert store.get("unknown")["unresolved"] == [2]
    assert "unresolved" not in store.get("confirmed")
    assert "run_id" not in store.get("draft")
    assert store.get("old")["unresolved"] == [4]
    with store.connect() as db:
        assert db.execute("SELECT run_id,content FROM artifacts").fetchall() == [
            (1, "saved")
        ]
        assert db.execute(
            "SELECT state,stopped,tokens FROM usage_records ORDER BY id"
        ).fetchall() == [
            ("committed", True, 51),
            ("unknown", True, 51),
            ("confirmed", True, 51),
            ("unknown", False, None),
        ]


def test_cancel_during_dispatch_commit(dsn, monkeypatch):
    import threading

    from test_upgrade_calls import codex

    from lumine.codex_ssh import CodexSSH

    r = Runner(Store(dsn), codex(monkeypatch))
    online(r.store)
    key = r.create(dict(PARAMS, mode="direct", strategy="load"), uid=1)["id"]
    r.queue.enqueue(key, 1, 1)
    item = r.queue.claim()
    entered = threading.Event()
    resume = threading.Event()
    original = Execution.sending
    sent = []

    def slow_commit(self, *args):
        original(self, *args)
        entered.set()
        assert resume.wait(5)

    async def invoke(self, *args):
        sent.append(True)
        raise ConnectionResetError()

    monkeypatch.setattr(Execution, "sending", slow_commit)
    monkeypatch.setattr(CodexSSH, "invoke", invoke)

    async def scenario():
        assert r.queue.begin(item.row)
        job = asyncio.create_task(Execution(r.queue, item).run())
        assert await asyncio.to_thread(entered.wait, 5)
        job.cancel()
        await asyncio.sleep(0)
        resume.set()
        with pytest.raises(asyncio.CancelledError):
            await job
        r.queue.finish(item.row, "paused", "暂停")

    asyncio.run(scenario())
    assert not sent
    assert r.store.get(key)["state"] == "paused"
    with r.store.connect() as db:
        assert db.execute(
            "select state,stopped,sent_at from usage_records"
        ).fetchone() == ("cancelled", True, None)
        assert db.execute("select calls,inflight from task_runs").fetchone() == (0, 0)
