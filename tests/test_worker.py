import time

from lab import lab, port, stop


def test_real_worker_and_http_adapter_across_replicas(dsn):
    with lab(dsn, port(), 2) as (c, workers, _servers):

        def wait(check):
            for _ in range(150):
                if check():
                    return
                time.sleep(0.15)
            raise AssertionError(c.get("/api/overview").json()["events"][:3])

        def submit(agent, goal, mode="direct"):
            r = c.post(
                "/api/tasks",
                json={
                    "title": goal,
                    "goal": goal,
                    "criteria": "test",
                    "agent_id": agent,
                    "mode": mode,
                    "budget": 3,
                },
            )
            path = "/api/tasks/" + r.json()["id"]
            c.post(path + "/run", json={}).raise_for_status()
            return path

        wait(
            lambda: (
                sum(a["available"] for a in c.get("/api/overview").json()["agents"])
                == 4
            )
        )
        assert c.post("/api/hosts/2/probe").json()["version"] == "1.2.3"
        import pytest
        from websockets.exceptions import InvalidStatus
        from websockets.sync.client import connect

        with (
            pytest.raises(InvalidStatus),
            connect(
                str(c.base_url).replace("http", "ws").rstrip("/") + "/api/worker/2",
                additional_headers={
                    "Authorization": "Bearer invalid",
                    "X-Lumine-Worker": "2.0.0",
                    "X-Lumine-Protocol": "2",
                },
            ),
        ):
            raise AssertionError("invalid token accepted")
        paths = [submit(a, "test") for a in (2, 3, 4)]
        wait(lambda: all(c.get(p).json()["state"] == "completed" for p in paths))
        for p in paths:
            run = c.get(p + "/runs").json()[0]
            assert (
                run["actual_model"] == "test-cli"
                and "hidden-value" not in run["content"]
            )
        bad = submit(2, "SLOW")
        wait(lambda: c.get(bad).json()["state"] == "running")
        wait(
            lambda: any(
                u["state"] == "running"
                for u in c.get(bad + "/runs").json()[0]["usage"] or []
            )
        )
        stop(workers[0])
        # A new Worker process cannot inherit an earlier process's receipt.
        c.restart(workers[0])
        good = submit(4, "test")
        wait(lambda: c.get(bad).json()["state"] == "waiting")
        wait(lambda: c.get(good).json()["state"] == "completed")
        rsi = submit(1, "test", "rsi")
        wait(lambda: c.get(rsi).json()["state"] == "completed")
        assert len(c.get(rsi).json()["history"][0]["rankings"]) == 3
        assert c.get(rsi + "/runs").json()[0]["usage"][0]["tokens"] == 32


def test_crash_preserves_queue_checkpoint_and_cursor(dsn):
    import httpx
    import psycopg

    with lab(dsn, port()) as (c, _workers, servers):
        client = servers[0][0]
        c.post(
            "/api/settings", json={"strategy": "load", "capacity": 1, "quota": 1}
        ).raise_for_status()

        def create(mode):
            task = c.post(
                "/api/tasks",
                json={
                    "mode": mode,
                    "agent_id": 1,
                    "title": "restart",
                    "tags": ["after-restart"] if mode == "direct" else [],
                    "goal": "restart",
                    "criteria": "check",
                    "budget": 9,
                },
            )
            path = "/api/tasks/" + task.json()["id"]
            c.post(path + "/run", json={}).raise_for_status()
            return path

        first = create("rsi")
        second = create("direct")
        with psycopg.connect(dsn, autocommit=True) as db:
            for _ in range(150):
                if db.execute("""SELECT 1 FROM task_runs r JOIN tasks t ON t.id=r.task_id
                    WHERE state='running' AND inflight>0 AND json_array_length(t.body->'world'->'nodes')>0""").fetchone():
                    break
                time.sleep(0.04)
            else:
                raise AssertionError(
                    "did not observe a committed checkpoint with an active call"
                )
            client.kill()
            client.wait(timeout=5)
            prev = db.execute(
                "SELECT body FROM tasks WHERE id=%s", (first.split("/")[-1],)
            ).fetchone()[0]
            assert prev["world"]["nodes"]
            c.restart(client)
            for _ in range(100):
                try:
                    if c.get("/api/health").is_success:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.1)
            assert c.get(first).json()["state"] == "running"
            assert c.get(second).json()["state"] == "queued"
            assert len(c.get(first + "/runs").json()) == 1
            # Accelerate expiry only after proving a valid lease wasn't disturbed.
            db.execute(
                "UPDATE task_runs SET expires=now()-interval '1 second' WHERE state='running'"
            )
            db.execute(
                """UPDATE hosts SET config=config||'{"tags":["after-restart"]}' WHERE id=1"""
            )
            for _ in range(100):
                if c.get(second).json()["state"] == "completed":
                    break
                time.sleep(0.1)
            assert c.get(second).json()["state"] == "completed"
            assert c.get(first).json()["state"] == "waiting"
            assert c.get(first).json()["world"] == prev["world"]
            assert c.post(first + "/run", json={}).status_code == 409
            assert c.post(first + "/confirm", json={}).status_code == 409
            pending = c.get(first).json()
            from concurrent.futures import ThreadPoolExecutor

            def confirm(_):
                with httpx.Client(
                    base_url=c.base_url,
                    cookies=c.cookies,
                    headers={"X-Lumine": "agent"},
                    trust_env=False,
                ) as browser:
                    return browser.post(
                        first + "/confirm",
                        json={
                            "expected": pending["run_id"],
                            "call_ids": pending["unresolved"],
                        },
                    ).status_code

            with ThreadPoolExecutor(2) as pool:
                assert sorted(pool.map(confirm, range(2))) == [202, 409]
            for _ in range(150):
                if c.get(first).json()["state"] == "completed":
                    break
                time.sleep(0.1)
            assert (
                c.get(first).json()["history"][0]["nodes"][:2]
                == prev["world"]["nodes"][:2]
            )
            chunk = c.get(first + "/events?limit=3").json()
            past = c.get(first + "/events?before=" + str(chunk[-1]["id"])).json()
            assert max(e["id"] for e in past) < chunk[-1]["id"]
            with c.stream(
                "GET",
                "/api/stream?uid=1",
                headers={"Last-Event-ID": str(chunk[-1]["id"])},
            ) as stream:
                next_id = next(
                    line for line in stream.iter_lines() if line.startswith("id:")
                )
                assert int(next_id.split(":")[1]) == chunk[-2]["id"]


def test_worker_lost_between_cancel_and_ack(dsn):
    import psycopg

    with lab(dsn, port(), 2) as (c, workers, _):
        for _ in range(100):
            if any(
                h["online"] and h["id"] == 2
                for h in c.get("/api/overview").json()["hosts"]
            ):
                break
            time.sleep(0.1)
        key = c.post(
            "/api/tasks",
            json={
                "agent_id": 2,
                "mode": "direct",
                "title": "stop",
                "goal": "SLOW",
                "criteria": "test",
            },
        ).json()["id"]
        path = "/api/tasks/" + key
        c.post(path + "/run", json={}).raise_for_status()
        with psycopg.connect(dsn, autocommit=True) as db:
            for _ in range(200):
                if db.execute("select 1 from worker_requests where sent").fetchone():
                    break
                time.sleep(0.05)
            else:
                raise AssertionError("missing dispatch")
            db.execute(
                "update task_runs set state='cancelling' where task_id=%s", (key,)
            )
            workers[0].kill()
            workers[0].wait(timeout=5)
        for _ in range(100):
            task = c.get(path).json()
            if task["state"] not in ("running", "cancelling"):
                break
            time.sleep(0.1)
        assert task["state"] == "waiting" and task["unresolved"]
        assert c.post(path + "/retry", json={}).status_code == 409
        assert not c.get("/api/overview").json()["hosts"][1]["online"]


def test_superseded_worker_cannot_refresh_or_reply(dsn, monkeypatch):
    import secrets

    from psycopg.types.json import Jsonb

    from lumine.bridge import Link
    from lumine.resources import Host
    from lumine.store import Store

    store = Store(dsn)
    token = secrets.token_hex(24)
    monkeypatch.setenv("LUMINE_RESOURCE_DUP_TOKEN", token)
    cfg = Host(name="unit", reference="DUP", runtime="codex", transport="worker")
    with store.connect() as db:
        host = db.execute(
            "insert into hosts(config) values(%s) returning id",
            (Jsonb(cfg.model_dump()),),
        ).fetchone()[0]
    old, new = Link(store, host), Link(store, host)
    assert not old.attach("Bearer " + token, 0, "old")
    assert old.attach("Bearer " + token, 2, "2.0")
    assert new.attach("Bearer " + token, 2, "2.1")
    new.accept({"type": "health", "data": {"version": "new", "active": 0}})
    old.accept({"type": "health", "data": {"version": "old", "active": 7}})
    old.detach()
    with store.connect() as db:
        assert db.execute("select version,protocol from worker_links").fetchone() == (
            "2.1",
            2,
        )
        assert db.execute("select health->>'version' from hosts").fetchone() == ("new",)
    assert old.outgoing() is None
    with store.connect() as db:
        db.execute("insert into tasks(id,owner_id,body) values('link',1,'{}')")
        db.execute(
            """insert into task_runs(task_id,owner_id,state,requirements,priority,host_id,epoch,expires,worker)
            values('link',1,'running','{}',0,%s,2,now()+interval '1 minute','replica')""",
            (host,),
        )
        db.execute(
            "insert into usage_records(run_id,operation,state) values(1,'direct','sent')"
        )
        db.execute(
            "insert into worker_requests(session,run_id,epoch,call_id,sent) values(%s,1,2,1,true)",
            (new.session,),
        )
    reply = {
        "type": "result",
        "id": 1,
        "epoch": 2,
        "run_id": 1,
        "call_id": 1,
        "output": ["model", "provider", "text"],
    }
    old.accept(reply)
    for field in ("epoch", "run_id", "call_id", "id"):
        new.accept({**reply, field: 99})
    with store.connect() as db:
        assert db.execute("select response from worker_requests").fetchone() == (None,)
    new.accept(reply)
    new.accept({**reply, "type": "failed"})
    with store.connect() as db:
        assert db.execute("select response from worker_requests").fetchone() == (
            {"output": reply["output"]},
        )


def test_http_permits_across_processes_and_credential_aliases(dsn):
    """Measure simultaneous HTTP requests inside the provider, not leases."""
    import psycopg

    with lab(dsn, port(), 2) as (c, _, servers):
        import httpx

        with httpx.Client(
            base_url=f"http://127.0.0.1:{servers[-1][1]}",
            cookies=c.cookies,
            headers={"X-Lumine": "agent"},
            trust_env=False,
        ) as second:

            def save(path, body):
                r = c.post("/api/" + path, json=body)
                r.raise_for_status()
                return r.json()["id"]

            data = c.get("/api/overview").json()
            base = data["hosts"][0]["config"]
            save("hosts?key=1", dict(base, capacity=5, call_capacity=2))

            ids = [1]
            for ref in ("CLOUD", "SHARED"):
                h = save(
                    "hosts",
                    dict(
                        base,
                        name=ref,
                        reference=ref,
                        capacity=5,
                        call_capacity=1 if ref == "CLOUD" else 2,
                    ),
                )
                ids.append(
                    next(
                        a["id"]
                        for a in c.get("/api/overview").json()["agents"]
                        if a["host_id"] == h
                    )
                )

            for h in [1, 4, 5]:
                assert c.post(f"/api/hosts/{h}/probe").json()["online"]

            def batch(agents):
                paths = []
                c.meter.peaks = {}
                c.meter.peak = c.meter.calls = 0
                for i, a in enumerate(agents):
                    client = second if i % 2 else c
                    payload = {
                        "mode": "rsi" if i == 0 else "direct",
                        "budget": 3,
                        "goal": "demo",
                        "criteria": "ok",
                        "title": "load",
                        "agent_id": a,
                    }
                    task = client.post("/api/tasks", json=payload)
                    task.raise_for_status()
                    path = "/api/tasks/" + task.json()["id"]
                    client.post(path + "/run", json={}).raise_for_status()
                    paths.append(path)
                for _ in range(200):
                    if all(c.get(p).json()["state"] == "completed" for p in paths):
                        break
                    time.sleep(0.1)
                else:
                    raise AssertionError([c.get(p).json()["state"] for p in paths])
                assert c.meter.calls == len(agents) + 7
                print("provider peaks", c.meter.peaks, c.meter.peak)
                return c.meter.peak

            assert batch([1, ids[1]] * 4) > 3
            assert c.meter.peaks["CLOUD"] > 1
            assert batch([1, ids[2]] * 4) > 3
            assert c.meter.peaks["v1"] > 2
            # Exercise both persisted configs and requests from an older console.
            with psycopg.connect(dsn) as db:
                db.execute(
                    """UPDATE hosts SET config=config||'{"pool":"ACCOUNT","pool_capacity":1}'
                    WHERE id IN (1,4)"""
                )
            assert batch([1, ids[1]] * 4) > 3
            for host in c.get("/api/overview").json()["hosts"]:
                assert "pool_limit" not in host and "call_limit" not in host
                assert not {"capacity", "call_capacity"}.intersection(host["config"])
                assert not {"pool", "pool_capacity"}.intersection(host["config"])
                if host["id"] in (1, 4):
                    save(
                        f"hosts?key={host['id']}",
                        dict(host["config"], pool="ACCOUNT", pool_capacity=1),
                    )
            with psycopg.connect(dsn) as db:
                assert not db.execute(
                    "SELECT 1 FROM hosts WHERE config ?| ARRAY['pool','pool_capacity']"
                ).fetchone()
                assert not db.execute(
                    """SELECT 1 FROM usage_records WHERE pool IS NOT NULL
                    OR pool_limit IS NOT NULL OR credential IS NOT NULL"""
                ).fetchone()


def test_worker_does_not_claim_failed_on_wrapper_crash(monkeypatch, tmp_path):
    import asyncio
    import json

    from lumine import worker

    monkeypatch.setattr(worker, "ROOT", tmp_path)
    (tmp_path / "codex_host.py").write_text(
        "import os, signal, sys\nsys.stdin.readline()\nos.kill(os.getpid(),signal.SIGKILL)"
    )
    (tmp_path / "probe.py").write_text(
        "import sys, time\nsys.stdin.readline()\ntime.sleep(.3)\nprint('{}')"
    )
    messages = []

    class Socket:
        async def send(self, raw):
            messages.append(json.loads(raw))

        async def ping(self):
            return asyncio.sleep(0, result=0.001)

        async def __aiter__(self):
            yield json.dumps(
                {
                    "type": "call",
                    "id": 1,
                    "run_id": 2,
                    "epoch": 3,
                    "call_id": 4,
                    "payload": {"prompt": "test", "schema": None},
                }
            )
            for _ in range(100):
                if any(m["type"] not in ("health", "started") for m in messages):
                    return
                await asyncio.sleep(0.02)

    asyncio.run(worker.serve(Socket(), "codex", []))
    assert [m["type"] for m in messages if m["type"] != "health"] == [
        "started",
        "unknown",
    ]


def test_local_wss_reconnect_after_controller_restart(dsn):
    import psycopg

    with (
        lab(dsn, port(), tls=True) as (c, workers, servers),
        psycopg.connect(dsn, autocommit=True) as db,
    ):

        def sessions():
            return set(
                db.execute(
                    "SELECT session FROM worker_links WHERE protocol=2"
                ).fetchall()
            )

        def ready(old):
            for _ in range(200):
                current = sessions()
                if len(current) == 2 and current.isdisjoint(old):
                    try:
                        if (
                            sum(
                                h["online"] and bool(h["link"])
                                for h in c.get("/api/overview").json()["hosts"]
                            )
                            == 2
                        ):
                            return current
                    except (ValueError, KeyError):
                        pass
                time.sleep(0.1)
            raise AssertionError("workers did not reconnect over WSS")

        before = ready(set())
        stop(servers[0][0])
        c.restart(servers[0][0])
        ready(before)
        assert all(w.poll() is None for w in workers)
        assert c.post("/api/hosts/2/probe").json()["online"]
        key = c.post(
            "/api/tasks",
            json={
                "title": "encrypted loopback",
                "goal": "test",
                "criteria": "ok",
                "mode": "direct",
                "agent_id": 2,
            },
        ).json()["id"]
        path = "/api/tasks/" + key
        c.post(path + "/run", json={}).raise_for_status()
        for _ in range(100):
            if c.get(path).json()["state"] == "completed":
                break
            time.sleep(0.1)
        assert c.get(path + "/runs").json()[0]["actual_model"] == "test-cli"
