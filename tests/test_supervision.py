"""Real WebSocket Worker, PostgreSQL and isolated CLI. Never call a provider."""

import json
import time
from pathlib import Path
from uuid import uuid4

import psycopg
from lab import lab, port


def wait_for(check, seconds=16):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if value := check():
            return value
        time.sleep(0.1)
    raise AssertionError("condition was not met")


def test_offline_completion_after_master_restart(dsn, tmp_path, monkeypatch):
    root = tmp_path.resolve()
    monkeypatch.setenv("HOME", str(root))
    repo = root / "repo"
    repo.mkdir()
    with (
        lab(
            dsn,
            port(),
            2,
            real_cli=Path(__file__).with_name("chat_cli.py").resolve(),
            project_roots=str(root),
        ) as (c, workers, servers),
        psycopg.connect(dsn, autocommit=True) as db,
    ):
        directory = (
            c.post(
                "/api/directories",
                json={"host_id": 2, "path": str(repo), "agent_ids": [2]},
            )
            .raise_for_status()
            .json()
        )
        target = {"directory_id": directory["id"], "agent_id": 2}
        msg = dict(target, client_id=str(uuid4()), content="LAB_DELAY")
        master = servers[-1][0]
        with c.stream("POST", "/api/native/send", json=msg, timeout=20) as stream:
            lines = (json.loads(line) for line in stream.iter_lines() if line.strip())
            thread = next(lines)["native_id"]
            master.kill()
            master.wait(5)
            dest = root / ".fixture-history" / (thread + ".json")
            wait_for(lambda: dest.exists() and "LAB_DELAY" in dest.read_text(), 6)
            assert workers[0].poll() is None
            c.restart(master)
            assert list(lines)[-1] == {"thread": thread}
        assert not c.get("/api/native/permits").json()
        assert db.execute(
            "SELECT count(*) FROM audit_logs WHERE action='native.send'"
        ).fetchone() == (1,)
        page = (
            c.post("/api/native/read", json=dict(target, thread=thread))
            .raise_for_status()
            .json()
        )
        assert [m["role"] for m in page["messages"]] == ["user", "assistant"]


def test_agy_prompt_survives_loss_of_single_controller(dsn, tmp_path, monkeypatch):
    from httpx import HTTPError

    root = tmp_path.resolve()
    monkeypatch.setenv("HOME", str(root))
    cli = Path(__file__).with_name("stream_cli.py").resolve()
    with lab(dsn, port(), project_roots=str(root), cli_paths={"agy": str(cli)}) as (
        c,
        workers,
        servers,
    ):
        agent = next(
            a["id"]
            for a in c.get("/api/overview").json()["agents"]
            if a["host_id"] == 2 and a["config"]["engine"] == "agy"
        )
        directory = (
            c.post(
                "/api/directories",
                json={"host_id": 2, "path": str(root), "agent_ids": [agent]},
            )
            .raise_for_status()
            .json()
        )
        target = {"directory_id": directory["id"], "agent_id": agent}
        command = c.post(
            "/api/native/send",
            json=dict(target, client_id=str(uuid4()), content="/help"),
        )
        assert "output" in json.loads(command.text.strip().splitlines()[-1])
        assert not c.get("/api/native/permits").json()
        master = servers[0][0]
        for stop in (False, True):
            msg = dict(target, client_id=str(uuid4()), content="LAB_RECONNECT")
            with c.stream("POST", "/api/native/send", json=msg, timeout=15) as stream:
                lines = (
                    json.loads(line) for line in stream.iter_lines() if line.strip()
                )
                thread = next(lines)["native_id"]
                prompt = next(line["prompt"] for line in lines if "prompt" in line)
                master.kill()
                master.wait(5)
            master = c.restart(master)

            def recovered():
                try:
                    rows = c.get("/api/native/permits").raise_for_status().json()
                    return rows and rows[0].get("prompt") and rows[0]
                except HTTPError:
                    return None

            permit = wait_for(recovered)
            assert (
                not permit["review"]
                and permit["thread"] == thread
                and permit["prompt"] == prompt
            )
            assert workers[0].poll() is None
            control = dict(target, client_id=msg["client_id"])

            def preview_after_reconnect(control=control, thread=thread):
                # The previous heartbeat and prompt can outlive the killed
                # process. As in the UI, retry only this read during reconnect.
                preview = c.post(
                    "/api/native/preview", json=dict(control, thread=thread)
                )
                if (
                    preview.status_code == 409
                    and "Worker 离线" in preview.json()["detail"]
                ):
                    return None
                assert preview.is_success, preview.text
                return preview.json()

            assert (
                wait_for(preview_after_reconnect)["questions"][0]["content"]
                == "LAB_RECONNECT"
            )
            if stop:
                c.post("/api/native/stop", json=control).raise_for_status()
            else:
                c.post(
                    "/api/native/answer",
                    json=dict(control, token=prompt["token"], choice="allow"),
                ).raise_for_status()
                wait_for(lambda: (root / "approved").exists())
                assert (root / "approved").read_text() == thread
            wait_for(lambda: not c.get("/api/native/permits").json())
        assert (root / "native-rsi.txt").read_text() == "AA"
        assert (root / "approved").read_text() != thread


def test_generation_fence_and_lost_dispatch(dsn, monkeypatch):
    import secrets

    from psycopg.types.json import Jsonb

    from lumine import native
    from lumine.bridge import Link
    from lumine.resources import Host
    from lumine.store import Store

    store = Store(dsn)
    token = secrets.token_hex(24)
    monkeypatch.setenv("LUMINE_RESOURCE_RESUME_TOKEN", token)
    host = Host(reference="RESUME", name="Resume", runtime="codex", transport="worker")
    with store.connect() as db:
        db.execute("insert into hosts(config) values(%s)", (Jsonb(host.model_dump()),))
        db.execute("insert into agents(host_id,config) values(1,'{}')")
        db.execute(
            "insert into work_directories(host_id,path,identity) values(1,'/tmp/project','1:2')"
        )
    instance = secrets.token_hex(32)

    def attach(process):
        link = Link(store, 1)
        assert link.attach("Bearer " + token, "2", "2.10.0", instance=process)
        return link

    original = attach(instance)
    client, lost = uuid4(), uuid4()
    rpc = uuid4().hex
    with store.connect() as db:
        for key in (client, lost):
            db.execute(
                """INSERT INTO native_permits
                (id,owner_id,host_id,agent_id,directory_id,link,expires,engine,rpc_id,sent)
                VALUES(%s,1,1,1,1,%s,now()+interval '1 minute','agy',%s,true)""",
                (key, original.session, rpc if key == client else uuid4().hex),
            )
    current = attach(instance)
    assert (
        original.session == current.session
        and original.connection != current.connection
    )
    original.detach()
    assert original.outgoing() is None
    current.accept({"type": "health", "data": {"managed": [str(client)]}})
    reply = {"id": rpc, "client_id": str(client), "data": {"thread": str(uuid4())}}
    assert native.record(original, reply) is None
    assert not native.record(current, dict(reply, id=uuid4().hex))
    with store.connect() as db:
        assert dict(db.execute("SELECT id,uncertain FROM native_permits")) == {
            client: False,
            lost: True,
        }
    assert native.record(current, reply)
    assert not native.record(current, reply)
    replacement = attach(secrets.token_hex(32))
    assert replacement.session != current.session
    assert native.record(current, reply) is None


def test_heartbeat_timeout_and_receipt_replay(monkeypatch):
    import asyncio

    from lumine import worker

    async def exercise():
        pool = worker.Supervisor("codex", [])
        started = asyncio.Event()
        finish = asyncio.Event()
        calls = []

        async def invoke(name, request, stop=None):
            if name == "probe.py":
                return {}
            calls.append(name)
            started.set()
            await finish.wait()
            assert not stop.is_set()
            return ["model", "provider", "done"]

        monkeypatch.setattr(worker, "invoke", invoke)
        ids = {"id": 1, "run_id": 11, "epoch": 1, "call_id": 4}

        class Socket:
            def __init__(self, fail=False, ack=False):
                self.fail, self.ack = fail, ack
                self.sent = []
                self.end = asyncio.Event()

            async def ping(self):
                async def pong():
                    if self.fail:
                        await started.wait()
                        raise TimeoutError
                    return 0.1

                return pong()

            async def send(self, raw):
                frame = json.loads(raw)
                self.sent.append(frame)
                if frame["type"] == "result":
                    self.end.set()

            async def __aiter__(self):
                yield json.dumps(
                    {**ids, "type": "call", "payload": {"prompt": "x", "schema": None}}
                )
                await self.end.wait()
                if self.ack:
                    yield json.dumps({"type": "receipt", "id": 1})

        await worker.serve(Socket(fail=True), pool.path, [], pool)
        assert not pool.jobs[1][1].is_set()
        finish.set()
        await pool.jobs[1][2]
        for ack in (False, True):
            ws = Socket(ack=ack)
            await worker.serve(ws, pool.path, [], pool)
            assert ws.sent[-1] == {
                **ids,
                "type": "result",
                "output": ["model", "provider", "done"],
            }
        assert not pool.outbox and calls == ["codex_host.py"]

    asyncio.run(asyncio.wait_for(exercise(), 5))


def test_direct_receipt_after_heartbeat_expiry(dsn):
    """Close only the transport. The lease and the single delivered call survive."""
    with (
        lab(dsn, port()) as (c, workers, _),
        psycopg.connect(dsn, autocommit=True) as db,
    ):
        key = (
            c.post(
                "/api/tasks",
                json={
                    "mode": "direct",
                    "agent_id": 2,
                    "title": "resume",
                    "goal": "SLOW",
                    "criteria": "one receipt",
                    "seconds": 35,
                },
            )
            .raise_for_status()
            .json()["id"]
        )
        path = "/api/tasks/" + key
        c.post(path + "/run", json={}).raise_for_status()
        route = wait_for(
            lambda: db.execute("""
            SELECT w.session,w.connection FROM worker_links w
            JOIN worker_requests q USING(session)
            JOIN usage_records u ON q.call_id=u.id WHERE u.state='running' AND w.host_id=2
        """).fetchone()
        )
        db.execute("UPDATE worker_links SET heartbeat='epoch' WHERE host_id=2")
        db.execute("SELECT pg_notify('lumine','host:2')")
        wait_for(
            lambda: db.execute(
                """SELECT 1 FROM worker_links WHERE host_id=2
             AND session=%s AND connection<>%s AND heartbeat>now()-interval '10 seconds'""",
                route,
            ).fetchone()
        )
        assert workers[0].poll() is None
        wait_for(lambda: c.get(path).json()["state"] == "completed", 25)
        (run,) = c.get(path + "/runs").json()
        assert run["calls"] == 1 and run["actual_model"] == "test-cli", [
            (r["id"], r["operation"], r["state"]) for r in run["usage"]
        ]


def test_native_send_does_not_deadlock_heartbeat(dsn, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from psycopg.types.json import Jsonb

    from lumine import native
    from lumine.bridge import Link
    from lumine.resources import Host
    from lumine.store import Store

    store = Store(dsn)
    token = uuid4().hex
    monkeypatch.setenv("LUMINE_RESOURCE_SYNC_TOKEN", token)
    host = Host(reference="SYNC", name="Sync", runtime="codex", transport="worker")
    with store.connect() as db:
        db.execute("INSERT INTO hosts(config) VALUES(%s)", (Jsonb(host.model_dump()),))
        db.execute(
            "INSERT INTO work_directories(host_id,path,identity) VALUES(1,'/tmp/project','1:2')"
        )
    link = Link(store, 1)
    assert link.attach("Bearer " + token, "2", "2.10.0", instance=token * 2)
    health = {"type": "health", "data": {"projects": True, "engines": {"agy": "1.6.4"}}}
    link.accept(health)
    with store.connect() as db:
        db.execute("INSERT INTO directory_agents VALUES(1,1,1)")
    send = native.Send(directory_id=1, agent_id=1, client_id=uuid4(), content="test")

    # Pause after heartbeat locks hosts. Let send reach its first conflicting
    # lock, then resume heartbeat and update worker_links in the same transaction.
    locked = Event()
    current = link.current

    def interleave(db):
        locked.set()
        # pg_stat_activity can cache a snapshot taken before the sender connects.
        # Look up the actual pending lock in this transaction instead.
        wait_for(
            lambda: db.execute(
                "SELECT EXISTS (SELECT FROM pg_locks WHERE NOT granted AND pg_backend_pid() "
                "= ANY(pg_blocking_pids(pid)))"
            ).fetchone()["exists"],
            seconds=5,
        )
        return current(db)

    monkeypatch.setattr(link, "current", interleave)
    with ThreadPoolExecutor() as pool:
        heartbeat = pool.submit(link.accept, health)
        assert locked.wait(5)
        result = native.prepare(store, 1, send, "send")
        heartbeat.result(timeout=5)
    assert result[0] == link.session
    assert result[-1]["timeout"] == 3600  # Legacy Worker still needs a number.
    with store.connect() as db:
        assert db.execute("SELECT id FROM native_permits").fetchall() == [
            (send.client_id,)
        ]


def test_agy_reminder_never_stops_execution(dsn, tmp_path, monkeypatch):
    root = tmp_path.resolve()
    monkeypatch.setenv("HOME", str(root))
    cli = Path(__file__).with_name("stream_cli.py").resolve()
    with (
        lab(dsn, port(), project_roots=str(root), cli_paths={"agy": str(cli)}) as (
            c,
            _,
            _,
        ),
        psycopg.connect(dsn, autocommit=True) as db,
    ):
        agent = db.execute(
            """UPDATE agents SET config=jsonb_set(config,'{seconds}','1')
               WHERE host_id=2 AND config->>'engine'='agy' RETURNING id"""
        ).fetchone()[0]
        directory = (
            c.post(
                "/api/directories",
                json={"host_id": 2, "path": str(root), "agent_ids": [agent]},
            )
            .raise_for_status()
            .json()
        )
        target = {"directory_id": directory["id"], "agent_id": agent}
        call = dict(target, client_id=str(uuid4()))
        with c.stream(
            "POST",
            "/api/native/send",
            json=dict(call, content="LAB_RECONNECT"),
            timeout=35,
        ) as stream:
            lines = (json.loads(line) for line in stream.iter_lines() if line.strip())
            thread = next(lines)["native_id"]
            prompt = next(line["prompt"] for line in lines if "prompt" in line)
            # Cross the old CLI, RPC and permit deadlines (1, 13 and 21 seconds).
            time.sleep(22)
            (row,) = c.get("/api/native/permits").json()
            assert not row["review"] and row["prompt"] == prompt
            assert row["remind_after"] == 1 and row["elapsed_ms"] >= 21000
            assert c.post("/api/native/confirm", json=call).status_code == 403
            assert (
                c.post(
                    "/api/native/continue", json=dict(call, client_id=str(uuid4()))
                ).status_code
                == 403
            )
            c.post("/api/native/continue", json=call).raise_for_status()
            (row,) = c.get("/api/native/permits").json()
            assert row["remind_after"] is None and row["elapsed_ms"] >= 21000
            # A second tab still displaying the original reminder cannot stop it.
            assert c.post(
                "/api/native/stop", json=dict(call, from_reminder=True)
            ).json() == {"requested": False}
            c.post(
                "/api/native/answer",
                json=dict(call, token=prompt["token"], choice="allow"),
            ).raise_for_status()
            assert list(lines)[-1] == {"thread": thread}
        assert (root / "approved").read_text() == thread
        assert not c.get("/api/native/permits").json()
