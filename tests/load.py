"""Local load lab. Use an ephemeral database and local HTTP simulator only."""

import json
import os
import secrets
import subprocess
import sys
import threading
import time
from collections import Counter
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
from typing import ClassVar

import httpx
import psycopg
from alembic import command
from alembic.config import Config
from conftest import isolated_postgres
from lab import Provider, port, stop
from psycopg.conninfo import conninfo_to_dict
from psycopg.types.json import Json, Jsonb
from test_runner import PARAMS, Fake

from lumine.resources import AgentSpec, Host
from lumine.runner import Runner
from lumine.store import Store
from lumine.users import hash_password


class Meter(Provider):
    lock = threading.Lock()
    active = peak = 0
    observed: ClassVar[Counter] = Counter()

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with Meter.lock:
            Meter.active += 1
            Meter.peak = max(Meter.active, Meter.peak)
            Meter.observed[body["messages"][1]["content"]] += 1
        time.sleep(0.12)
        with Meter.lock:
            Meter.active -= 1
        self.send({"model": "lab-model", "choices": [{"message": {"content": "done"}}]})


def quantiles(samples):
    data = sorted(samples)
    return [round(data[round((len(data) - 1) * q)], 2) for q in (0.50, 0.95, 0.99)]


def bench(n, stack):
    dbs = isolated_postgres("-c", "shared_preload_libraries=pg_stat_statements")
    stack.callback(dbs.close)
    dsn = next(dbs)
    cfg = Config("alembic.ini")
    cfg.attributes["dsn"] = dsn
    os.environ["LUMINE_DB"] = "/dev/null/no-import"
    command.upgrade(cfg, "head")
    db = stack.enter_context(psycopg.connect(dsn, autocommit=True))
    db.execute("CREATE EXTENSION pg_stat_statements")
    runner = Runner(Store(dsn), Fake())
    template = runner.create(dict(PARAMS, strategy="load", mode="direct"), uid=1)
    key = template.pop("id")
    template.pop("owner_id")
    db.execute("DELETE FROM run_events")
    db.execute("DELETE FROM tasks WHERE id=%s", (key,))
    pwd = secrets.token_hex(24)
    db.execute(
        "update users set email='test@localhost',password_hash=%s,quota=16",
        (hash_password(pwd),),
    )
    ThreadingHTTPServer.request_queue_size = 256
    http = ThreadingHTTPServer(("127.0.0.1", 0), Meter)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    stack.callback(http.server_close)
    stack.callback(http.shutdown)
    url = f"http://127.0.0.1:{http.server_port}/v1"
    env = {
        "PG" + ("DATABASE" if k == "dbname" else k.upper()): v
        for k, v in conninfo_to_dict(dsn).items()
    }
    env.update(
        PATH=os.environ["PATH"],
        PYTHONPATH="src",
        LUMINE_BASE_URL=url,
        LUMINE_PROVIDER="api",
        LUMINE_API_KEY=secrets.token_hex(16),
        LUMINE_MODEL="lab-model",
        SECRET_KEY=secrets.token_hex(32),
    )
    for i in range(20):
        ref = f"LOCAL{i}"
        for k, v in (
            ("BASE_URL", url),
            ("MODEL", "lab-model"),
            ("API_KEY", secrets.token_hex(16)),
        ):
            env[f"LUMINE_RESOURCE_{ref}_{k}"] = v
        if i:
            h = Host(
                runtime="api", transport="http", name=ref, reference=ref, capacity=2
            )
            db.execute("insert into hosts(config) values(%s)", (Jsonb(h.model_dump()),))
        for j in range(5 if i else 4):
            a = AgentSpec(name=f"a{i}-{j}", host_id=i + 1)
            db.execute(
                "insert into agents(host_id,config) values(%s,%s)",
                (i + 1, Jsonb(a.model_dump())),
            )
    clients = []
    processes = []
    for _ in range(2):
        addr = port()
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "lumine.api:app",
                "--port",
                str(addr),
                "--log-level",
                "warning",
                "--no-access-log",
            ],
            env=env,
        )
        stack.callback(stop, proc)
        processes.append(proc)
        client = stack.enter_context(
            httpx.Client(
                base_url=f"http://127.0.0.1:{addr}",
                trust_env=False,
                timeout=30,
                headers={"X-Lumine": "agent"},
            )
        )
        clients.append(client)
        for _ in range(120):
            try:
                if client.get("/api/health").is_success:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.1)
        client.post(
            "/api/v1/auth/login", json={"email": "test@localhost", "password": pwd}
        ).raise_for_status()
    for _ in range(120):
        if sum(h["online"] for h in client.get("/api/overview").json()["hosts"]) == 20:
            break
        time.sleep(0.1)
    else:
        raise RuntimeError("inventory")
    counts = [0] * 6
    finished = threading.Event()

    def stream(i):
        with clients[i % 2].stream("GET", "/api/stream?uid=1") as s:
            s.raise_for_status()
            for line in s.iter_lines():
                if line.startswith("id:"):
                    counts[i] += 1
                    if finished.is_set():
                        break

    threads = [
        threading.Thread(target=stream, args=(i,), daemon=True) for i in range(6)
    ]
    for t in threads:
        t.start()
    stack.callback(finished.set)
    req = {
        k: template.get(k)
        for k in (
            "strategy",
            "mode",
            "tags",
            "runtime",
            "model_filter",
            "agent_id",
            "host_id",
            "workspace_id",
            "seconds",
            "call_limit",
        )
    }
    db.execute("select pg_stat_statements_reset()")
    with db.transaction():
        db.execute(
            """INSERT INTO tasks(id,body,owner_id)
            SELECT i::text,(%s::jsonb ||jsonb_build_object('id',i::text,'goal',i::text,'status','排队中','remaining',1))::json,1
            FROM generate_series(1,%s) i""",
            (Json(template), n),
        )
        db.execute(
            "INSERT INTO task_runs(task_id,owner_id,state,requirements,priority) SELECT id,1,'queued',%s,0 FROM tasks",
            (Jsonb(req),),
        )
    then = time.monotonic()
    api = []
    peak_conn = rss = peak_runs = 0
    finished_count = 0
    while time.monotonic() - then < max(180, n * 0.65):
        finished_count, inuse, connections = (
            db.execute("""SELECT count(ended_at),count(worker),
            (SELECT count(*) FROM pg_stat_activity WHERE datname=current_database()) FROM task_runs""").fetchone()
        )
        peak_conn = max(peak_conn, connections)
        peak_runs = max(peak_runs, inuse)
        rss = max(
            rss,
            sum(
                map(
                    int,
                    subprocess.check_output(
                        [
                            "ps",
                            "-o",
                            "rss=",
                            "-p",
                            ",".join(str(p.pid) for p in processes),
                        ]
                    ).split(),
                )
            ),
        )
        if finished_count >= n:
            break
        t = time.monotonic()
        clients[len(api) % 2].get("/api/overview").raise_for_status()
        api.append((time.monotonic() - t) * 1000)
        time.sleep(0.15)
    elapsed = time.monotonic() - then
    events = db.execute("select count(*) from run_events").fetchone()[0]
    for _ in range(100):
        if min(counts) == events:
            break
        time.sleep(0.1)
    controllers = db.execute(
        "select count(distinct executor) from run_allocations"
    ).fetchone()[0]
    sql = db.execute(
        "select sum(calls) from pg_stat_statements where dbid=(select oid from pg_database where datname=current_database())"
    ).fetchone()[0]
    durations = [
        float(x[0])
        for x in db.execute(
            "select extract(epoch from started_at-created_at) from task_runs where started_at is not null"
        )
    ]
    total, claims, dead = db.execute("""SELECT count(distinct r.id),count(a.run_id),
        (SELECT deadlocks FROM pg_stat_database WHERE datname=current_database())
        FROM task_runs r LEFT JOIN run_allocations a ON a.run_id=r.id
        WHERE r.state='completed'""").fetchone()
    duplicates = db.execute(
        "select count(*)-count(distinct run_id) from run_allocations"
    ).fetchone()[0]
    print(
        json.dumps(
            {
                "tasks": n,
                "controllers": controllers,
                "events": events,
                "seconds": round(elapsed, 2),
                "throughput": round(total / elapsed, 2),
                "api_count": len(api),
                "api_ms": quantiles(api),
                "wait_s": quantiles(durations),
                "connections": peak_conn,
                "peak_runs": peak_runs,
                "peak_http": Meter.peak,
                "rss_mib": round(rss / 1024, 1),
                "queries": int(sql),
                "statements_s": round(float(sql) / elapsed, 1),
                "sse": counts,
                "duplicate_claims": duplicates,
                "repeat_http": sum(Meter.observed.values()) - len(Meter.observed),
                "missing": n - total,
                "deadlocks": dead,
            }
        ),
        flush=True,
    )
    assert total == claims == len(Meter.observed) == sum(Meter.observed.values()) == n
    assert (
        not duplicates
        and not dead
        and counts == [events] * 6
        and controllers == 2
        and Meter.peak <= 16
    )
    finished.set()
    db.execute(
        "INSERT INTO run_events(task_id,owner_id,kind,message) VALUES('1',1,'test','end')"
    )
    for t in threads:
        t.join(3)


if __name__ == "__main__":
    with ExitStack() as stack:
        bench(int(sys.argv[1]) if len(sys.argv) > 1 else 1000, stack)
