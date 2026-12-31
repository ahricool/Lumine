import asyncio
import json

import httpx
import psycopg
from test_runner import PARAMS, Fake

from lumine.api import create_app
from lumine.runner import Runner
from lumine.store import Store
from lumine.users import hash_password


def test_private_resources_logs_usage_and_audit(dsn, sign_in, monkeypatch):
    secret = "never-store-worker-secret-123456789"
    monkeypatch.setenv("LUMINE_RESOURCE_W_TOKEN", secret)

    async def check():
        app = create_app(dsn, Fake())
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test",
                headers={"X-Lumine": "agent"},
            ) as c,
        ):
            await sign_in(c)
            cfg = {
                "name": "unit",
                "runtime": "codex",
                "transport": "worker",
                "reference": "W",
            }
            bad = await c.post("/api/hosts", json={**cfg, "password": secret})
            assert bad.status_code == 422 and secret not in bad.text
            h = (await c.post("/api/hosts", json=cfg)).json()["id"]
            spec = {"name": "private", "host_id": h}
            assert (await c.post("/api/agents", json=spec)).status_code in (404, 405)
            from lumine.resources import ensure_engines

            with Store(dsn).session() as db:
                ensure_engines(db, h, ["codex"])
                a = db.execute(
                    "SELECT id FROM agents WHERE host_id=%s", (h,)
                ).fetchone()["id"]
            assert (
                await c.post(f"/api/hosts?key={h}", json=dict(cfg, name="updated"))
            ).is_success
            space = (
                await c.post("/api/workspaces", json={"name": "x", "project": "test"})
            ).json()["id"]
            task = (
                await c.post(
                    "/api/tasks",
                    json={
                        **PARAMS,
                        "goal": f"secret={secret}",
                        "agent_id": a,
                        "workspace_id": space,
                    },
                )
            ).json()
            path = "/api/tasks/" + task["id"]
            assert (await c.post(path + "/run", json={})).is_success
            for url in (
                path,
                path + "/runs",
                path + "/events",
                "/api/overview",
                "/api/tasks",
            ):
                result = await c.get(url)
                assert result.is_success and secret not in result.text
            with psycopg.connect(dsn) as db:
                for table in (
                    "tasks",
                    "task_runs",
                    "run_events",
                    "hosts",
                    "agents",
                    "audit_logs",
                ):
                    assert secret not in json.dumps(
                        db.execute(f"select row_to_json(x) from {table} x").fetchall()
                    )
                assert db.execute("select count(*) from audit_logs").fetchone()[0] >= 2
                db.execute(
                    "insert into users(username,email,role,password_hash) values ('user','u@local','user',%s)",
                    (hash_password("test-user"),),
                )
            await c.post("/api/v1/auth/logout")
            assert (
                await c.post(
                    "/api/v1/auth/login",
                    json={"email": "u@local", "password": "test-user"},
                )
            ).is_success
            assert (await c.get("/api/stream?uid=1")).status_code == 401
            assert len((await c.get("/api/overview")).json()["hosts"]) == 1
            for url in (path, path + "/events", path + "/runs"):
                assert (await c.get(url)).status_code == 404
            assert (await c.delete(path)).status_code == 404
            for op in ("pause", "run", "cancel", "retry", "confirm"):
                assert (await c.post(path + "/" + op, json={})).status_code == 404
            for field, key in (
                ("workspace_id", space),
                ("agent_id", a),
                ("host_id", h),
            ):
                assert (
                    await c.post("/api/tasks", json={**PARAMS, field: key})
                ).status_code == 403
            assert (await c.post("/api/hosts", json=cfg)).status_code == 403
            assert (await c.post(f"/api/hosts/{h}/probe")).status_code == 403
            assert (await c.post("/api/agents", json=spec)).status_code in (404, 405)

    asyncio.run(check())


def test_priority_snapshot_and_task_call_budget(dsn):
    async def check():
        runner = Runner(Store(dsn), Fake())
        low, high = [
            runner.create(dict(PARAMS, priority=i, call_limit=1), uid=1) for i in (1, 5)
        ]
        for task in (low, high):
            runner.queue.enqueue(task["id"], 1, 1)
        item = runner.queue.claim()
        assert item.task["id"] == high["id"]
        with runner.store.connect() as db:
            db.execute("""UPDATE agents SET config=config||'{"name":"changed"}'""")
        await runner.execute(item)
        with runner.store.connect() as db:
            assert db.execute(
                "SELECT snapshot->'agent'->>'name',calls,state,worker FROM task_runs WHERE id=%s",
                (item.row["id"],),
            ).fetchone() == ("Lumine", 1, "failed", None)
        assert runner.queue.claim().task["id"] == low["id"]

    asyncio.run(check())
