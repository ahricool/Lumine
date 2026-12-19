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
            assert c.post(
                first + "/confirm",
                json={"expected": pending["run_id"], "call_ids": pending["unresolved"]},
            ).is_success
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


def test_http_permits_across_processes_and_credential_aliases(dsn):
    """Measure simultaneous HTTP requests inside the provider, not leases."""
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
            save(
                "hosts?key=1", dict(base, capacity=5, call_capacity=2, pool_capacity=2)
            )
            save("agents?key=1", dict(data["agents"][0]["config"], capacity=5))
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
                        pool_capacity=2,
                    ),
                )
                ids.append(save("agents", {"host_id": h, "name": ref, "capacity": 5}))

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

            assert batch([1, ids[1]] * 4) == 3
            assert c.meter.peaks == {"v1": 2, "CLOUD": 1}
            assert batch([1, ids[2]] * 4) == 2
            data = c.get("/api/overview").json()
            for h in data["hosts"]:
                if h["id"] in (1, 4):
                    save(
                        f"hosts?key={h['id']}",
                        dict(h["config"], pool="ACCOUNT", pool_capacity=1),
                    )
            assert batch([1, ids[1], 1, ids[1]]) == 1
