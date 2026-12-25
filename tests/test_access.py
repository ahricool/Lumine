"""Recheck grants at submission and dispatch, never delegate task visibility."""

import secrets

import psycopg
from fastapi.testclient import TestClient
from test_runner import PARAMS, Fake

from lumine.api import create_app
from lumine.users import hash_password


def test_grants_and_revocation(dsn):
    pwd = secrets.token_hex(15)
    with psycopg.connect(dsn) as db:
        db.execute(
            "insert into users(email,username,role) values ('a@local','a','user'),('b@local','b','user')"
        )
        db.execute("update users set password_hash=%s", (hash_password(pwd),))
        emails = [r[0] for r in db.execute("select email from users order by id")]
    with TestClient(create_app(dsn, Fake()), headers={"X-Lumine": "agent"}) as c:

        def login(n):
            c.post("/api/v1/auth/logout")
            return c.post(
                "/api/v1/auth/login", json={"email": emails[n - 1], "password": pwd}
            )

        assert login(1).is_success
        users = c.get("/api/users").json()["users"]
        assert len(users) == 3 and all("quota" not in u for u in users)
        assert c.post(
            "/api/settings", json={"strategy": "load", "quota": 1, "capacity": 1}
        ).is_success
        assert c.get("/api/overview").json()["settings"] == {"strategy": "load"}

        def update(n, **kw):
            return c.post(
                f"/api/users/{n}",
                json={"role": "user", "quota": 0, "enabled": True, **kw},
            )

        assert update(2).is_success
        host = {
            "name": "team",
            "transport": "worker",
            "reference": "TEAM",
            "runtime": "codex",
            "users": [2],
        }
        assert c.post("/api/hosts", json=host).json()["id"] == 2
        # Legacy grants and references are still enforced for old tasks.
        from psycopg.types.json import Jsonb

        from lumine.resources import AgentSpec

        with psycopg.connect(dsn) as db:
            for name, users in (("unit", [2, 3]), ("private", [])):
                db.execute(
                    "INSERT INTO agents(host_id,config) VALUES(2,%s)",
                    (Jsonb(AgentSpec(name=name, host_id=2, users=users).model_dump()),),
                )
        assert login(3).is_success
        assert c.get("/api/users").status_code == 403
        assert update(2, quota=9).status_code == 403

        def grant(allow):
            return c.post(
                "/api/users/3/access",
                json={"resource": "hosts", "key": 2, "allowed": allow},
            )

        assert grant(True).status_code == 403

        def submit(**kw):
            return c.post("/api/tasks", json=dict(PARAMS, strategy="load", **kw))

        assert submit(agent_id=2).status_code == 403
        assert submit(host_id=2).status_code == 403
        assert login(2).is_success
        assert submit(agent_id=3).status_code == 403
        key = submit(agent_id=2).json()["id"]
        path = "/api/tasks/" + key
        assert c.post(path + "/run", json={}).is_success
        assert login(1).is_success
        assert c.get(path).status_code == 404
        assert c.get(path + "/runs").status_code == 404
        assert grant(True).is_success
        assert grant(False).is_success
        assert c.get("/api/users").json()["audit"][0]["action"] == "hosts.grant"
        assert c.post("/api/hosts?key=2", json={**host, "users": []}).is_success
        assert update(2, quota=2).is_success
        with psycopg.connect(dsn) as db:
            db.execute(
                """UPDATE hosts SET health='{"online":true,"version":"1"}',checked_at=now() WHERE id=2"""
            )
        assert not c.app.state.runner.queue.claim()
        assert login(2).is_success
        assert c.get(path).json()["state"] == "queued"
        assert c.post(path + "/pause", json={}).is_success
        assert c.post(path + "/resume", json={}).status_code == 403
        cookie = c.cookies.get("session")
        assert login(1).is_success
        assert update(2, enabled=False).is_success
        assert (
            c.get("/api/tasks", headers={"Cookie": "session=" + cookie}).status_code
            == 401
        )
        logs = c.get("/api/users").json()["audit"]
        assert any(
            x["action"] == "users.update" and x["details"]["after"]["enabled"] is False
            for x in logs
        )
        assert login(2).status_code == 401


def test_default_resource_bypass(dsn):
    import pytest

    from lumine.runner import Runner
    from lumine.store import Store

    runner = Runner(Store(dsn), Fake())
    with runner.store.connect() as db:
        db.execute(
            "insert into users(email,username,role) values ('c@local','c','user')"
        )
        db.execute("""update agents set config=config||'{"shared":false}'""")
    with pytest.raises(PermissionError):
        runner.create(PARAMS, uid=2)


def test_blocked_pages_do_not_starve_the_other_account(dsn):
    from psycopg.types.json import Jsonb

    from lumine.runner import Runner
    from lumine.store import Store

    runner = Runner(Store(dsn), Fake())
    with runner.store.connect() as db:
        db.execute(
            "insert into users(email,username,role) values('other@local','other','user')"
        )
    head = runner.create(PARAMS, uid=1)
    runner.queue.enqueue(head["id"], 1, 1)
    with runner.store.connect() as db:
        req = db.execute("select requirements from task_runs").fetchone()[0]
        db.execute(
            """insert into tasks(id,owner_id,body) select i::text,1,'{}' from generate_series(1,99) i"""
        )
        db.execute(
            """insert into task_runs(task_id,owner_id,priority,requirements,state)
        select id,1,0,%s,'queued' from tasks where id<>%s""",
            (Jsonb(req), head["id"]),
        )
        db.execute("update users set enabled=false where id=1")
    tail = runner.create(PARAMS, uid=2)
    runner.queue.enqueue(tail["id"], 2, 1)
    assert runner.queue.claim().row["task_id"] == tail["id"]
