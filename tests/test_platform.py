"""End-to-end scheduling with isolated real PostgreSQL and two independent SSH servers."""

import asyncio
import shlex
import sys
from contextlib import AsyncExitStack

import asyncssh
import httpx
import pytest
from test_codex_ssh import Server
from test_runner import PARAMS, Fake

from lumine.api import create_app
from lumine.codex_ssh import COMMAND
from lumine.runner import Runner
from lumine.scheduler import Lost
from lumine.store import Store
from lumine.transport import PROBE


def test_fencing_timeout_and_recovery(dsn):
    store = Store(dsn)
    a, b = [Runner(store, Fake()) for _ in range(2)]
    first, second = [a.create(PARAMS, uid=1) for _ in range(2)]
    for t in (first, second):
        a.queue.enqueue(t["id"], 1, 1)
    lease = a.queue.claim().row
    assert a.queue.begin(lease)
    assert a.queue.pulse(lease) == "running"
    other = b.queue.claim().row
    assert other["id"] != lease["id"]
    assert not b.queue.claim()
    with store.connect() as db:
        db.execute(
            "update task_runs set expires=now()-interval '1 second' where id=%s",
            (lease["id"],),
        )
    renewed = b.queue.claim().row
    assert renewed["id"] == lease["id"] and renewed["epoch"] > lease["epoch"]
    with pytest.raises(Lost):
        a.queue.finish(lease, "failed", "stale")
    with pytest.raises(Lost):
        a.queue.pulse(lease)
    with store.connect() as db:
        db.execute(
            "update task_runs set inflight=1, expires=now()-interval '1 second' where id=%s",
            (renewed["id"],),
        )
    assert not a.queue.claim()
    assert store.get(first["id"])["state"] == "waiting"
    with pytest.raises(ValueError):
        a.queue.enqueue(first["id"], 1, 1)
    pending = store.get(first["id"])
    with pytest.raises(ValueError):
        a.queue.enqueue(first["id"], 1, 1, "confirm")
    a.queue.enqueue(
        first["id"], 1, 1, "confirm", pending["run_id"], pending["unresolved"]
    )
    assert a.queue.claim().row["id"] != lease["id"]


def fake_cli(path):
    path.write_text(f"""#!{sys.executable}
import sys,time
from pathlib import Path
if "--version" in sys.argv:
    print("codex-cli 1.2.3")
elif sys.argv[1]=="mcp":
    print("[]")
else:
    text=sys.stdin.read()
    time.sleep(15 if "SLOW" in text else .25)
    print("model: test-cli",file=sys.stderr)
    print("provider: test",file=sys.stderr)
    print("user",file=sys.stderr)
    Path("answer.txt").write_text("done password=hidden-value")
""")
    path.chmod(0o700)


async def submit(c, agent=None, goal="demo", **kw):
    result = await c.post(
        "/api/tasks",
        json=dict(
            title="demo",
            goal=goal,
            criteria="demo",
            mode="direct",
            agent_id=agent,
            strategy="load",
            **kw,
        ),
    )
    assert result.status_code == 201, result.text
    key = result.json()["id"]
    result = await c.post(f"/api/tasks/{key}/run", json={})
    assert result.status_code == 202, result.text
    return key


async def until(c, key, states, seconds=20):
    async with asyncio.timeout(seconds):
        while True:
            task = (await c.get("/api/tasks/" + key)).json()
            if task["state"] in states:
                return task
            if task["state"] in ("failed", "waiting", "timeout"):
                pytest.fail(task["stage"])
            await asyncio.sleep(0.12)


def test_two_hosts_three_agents_ten_tasks_and_disconnect(
    dsn, sign_in, tmp_path, monkeypatch
):
    cli = tmp_path / "codex"
    fake_cli(cli)
    monkeypatch.setenv("LUMINE_API_KEY", "")

    async def check():
        app = create_app(dsn)
        replica = create_app(dsn)
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(app.router.lifespan_context(app))
            await stack.enter_async_context(replica.router.lifespan_context(replica))
            c = await stack.enter_async_context(
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://test",
                    headers={"X-Lumine": "agent"},
                )
            )
            await sign_in(c)
            agents = []
            hosts = []
            active = [0, 0]
            peak = [0, 0]
            sessions = [set(), set()]
            listeners = []

            async def handle(channel, index):
                assert channel.command in (PROBE, COMMAND)
                if channel.command == COMMAND:
                    active[index] += 1
                    peak[index] = max(peak[index], active[index])
                    sessions[index].add(channel)
                proc = await asyncio.create_subprocess_exec(
                    *shlex.split(channel.command)[1:],
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                )
                proc.stdin.write((await channel.stdin.readline()).encode())
                await proc.stdin.drain()
                remote = asyncio.create_task(channel.stdin.read())
                done = asyncio.create_task(proc.wait())
                await asyncio.wait([remote, done], return_when=asyncio.FIRST_COMPLETED)
                proc.stdin.close()
                remote.cancel()
                await done
                if channel.command == COMMAND:
                    active[index] -= 1
                    sessions[index].discard(channel)
                if not channel.is_closing():
                    channel.stdout.write((await proc.stdout.read()).decode())
                    channel.exit(proc.returncode)

            identity = asyncssh.generate_private_key("ssh-ed25519")

            class KeyServer(Server):
                def public_key_auth_supported(self):
                    return True

                def password_auth_supported(self):
                    return False

                def validate_public_key(self, username, key):
                    return username == "user" and key == identity.convert_to_public()

            for i, name in enumerate(["A", "B"]):
                key = asyncssh.generate_private_key("ssh-ed25519")
                listener = await asyncssh.listen(
                    "127.0.0.1",
                    0,
                    server_factory=KeyServer if i else Server,
                    server_host_keys=[key],
                    process_factory=lambda channel, n=i: handle(channel, n),
                )
                listeners.append(await stack.enter_async_context(listener))
                for k, v in {
                    "USERNAME": "user",
                    "PASSWORD": "test-password",
                    "HOST_KEY": key.export_public_key().decode(),
                    "CODEX_PATH": str(cli),
                }.items():
                    monkeypatch.setenv(f"LUMINE_RESOURCE_{name}_{k}", v)
                if i:
                    monkeypatch.delenv("LUMINE_RESOURCE_B_PASSWORD")
                    monkeypatch.setenv(
                        "LUMINE_RESOURCE_B_PRIVATE_KEY",
                        identity.export_private_key().decode(),
                    )
                host = (
                    await c.post(
                        "/api/hosts",
                        json={
                            "name": name,
                            "address": "127.0.0.1",
                            "port": listener.get_port(),
                            "capacity": 2 - i,
                            "reference": name,
                            "runtime": "codex",
                        },
                    )
                ).json()["id"]
                hosts.append(host)
                info = await c.post(f"/api/hosts/{host}/probe")
                assert info.json()["version"] == "1.2.3", info.text
                agents.append(
                    next(
                        a["id"]
                        for a in (await c.get("/api/overview")).json()["agents"]
                        if a["host_id"] == host
                    )
                )
            keys = await asyncio.gather(
                *(submit(c, runtime="codex") for _ in range(10))
            )
            async with asyncio.timeout(20):
                while sum(active) < 3:
                    await asyncio.sleep(0.05)
            overview = await c.get("/api/overview")
            assert all("capacity" not in h["config"] for h in overview.json()["hosts"])
            assert "test-password" not in overview.text
            results = await asyncio.gather(
                *(until(c, key, ["completed"], 60) for key in keys)
            )
            assert peak[0] > 2 and peak[1] > 1
            assert all("hidden-value" not in str(t) for t in results)
            with Store(dsn).connect() as db:
                assert {
                    a for (a,) in db.execute("SELECT DISTINCT agent_id FROM task_runs")
                } == set(agents)
                assert db.execute("SELECT count(*) FROM artifacts").fetchone() == (10,)
            bad = await submit(c, agents[0], "SLOW")
            good = await submit(c, agents[1])
            async with asyncio.timeout(10):
                while not sessions[0]:
                    await asyncio.sleep(0.05)
            listeners[0].close()
            for chan in list(sessions[0]):
                chan.close()
            assert not (await c.post(f"/api/hosts/{hosts[0]}/probe")).json()["online"]
            await until(c, bad, ["waiting"])
            await until(c, good, ["completed"])
            slow = await submit(c, agents[1], "SLOW", seconds=1)
            await until(c, slow, ["timeout"])
            blocked = await submit(c, agents[0])
            await asyncio.sleep(0.6)
            assert (await c.get("/api/tasks/" + blocked)).json()["state"] == "queued"
            assert (await c.post("/api/tasks/" + blocked + "/cancel")).json()[
                "state"
            ] == "cancelled"

    asyncio.run(check())


def test_cross_host_recovery_requires_compatible_snapshot(dsn, monkeypatch):
    from psycopg.types.json import Jsonb

    from lumine.model import Agent
    from lumine.resources import AgentSpec, Host

    monkeypatch.setenv("LUMINE_API_KEY", "")
    first, second = [Runner(Store(dsn), Agent()) for _ in range(2)]
    with first.store.connect() as db:
        for i in range(2):
            cfg = Host(
                name="w",
                reference=f"W{i}",
                transport="worker",
                runtime="codex",
                tags=["gpu"],
            )
            key = db.execute(
                """INSERT INTO hosts(config,health,checked_at)
                VALUES(%s,'{"online":true,"version":"1.0"}',now()) RETURNING id""",
                (Jsonb(cfg.model_dump()),),
            ).fetchone()[0]
            db.execute(
                """INSERT INTO worker_links(host_id,session,heartbeat,protocol,version)
                VALUES(%s,%s,now(),2,'2.5.0')""",
                (key, f"worker-{key}"),
            )
            spec = AgentSpec(
                host_id=key, name="unit", revision="v1" if i == 0 else "v2"
            )
            db.execute(
                "INSERT INTO agents(host_id,config) VALUES(%s,%s)",
                (key, Jsonb(spec.model_dump())),
            )
    params = dict(PARAMS, strategy="round", mode="rsi", tags=["gpu"])
    task = first.create(params, uid=1)
    first.queue.enqueue(task["id"], 1, 1)
    assert first.queue.claim() is None
    assert "2.6.0" in first.store.get(task["id"])["stage"]
    with first.store.connect() as db:
        db.execute("UPDATE worker_links SET version='2.6.0'")
    lease = first.queue.claim().row
    assert lease["host_id"] == 2
    with first.store.connect() as db:
        db.execute("UPDATE task_runs SET expires=now()-interval '1 second'")
        db.execute("""UPDATE hosts SET health='{"online":false}' WHERE id=2""")
    assert second.queue.claim() is None
    assert "不兼容" in first.store.get(task["id"])["stage"]
    with first.store.connect() as db:
        db.execute(
            """UPDATE agents SET config=config||'{"revision":"v1"}' WHERE host_id=3"""
        )
    moved = second.queue.claim().row
    assert moved["host_id"] == 3 and moved["epoch"] == 2
    with first.store.connect() as db:
        assert db.execute(
            "SELECT host_id FROM run_allocations ORDER BY epoch"
        ).fetchall() == [(2,), (3,)]
    with pytest.raises(Lost):
        first.queue.finish(lease, "completed", "stale", task)
