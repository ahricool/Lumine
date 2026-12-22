"""Upgrade and dispatch boundaries for project sessions."""

import psycopg
import pytest
from alembic import command
from fastapi.testclient import TestClient
from test_runner import PARAMS, Fake

from lumine.api import create_app
from lumine.users import hash_password


def test_sessions_upgrade_keeps_old_data(empty_dsn, migration):
    command.upgrade(migration, "0006_workers")
    with psycopg.connect(empty_dsn) as db:
        db.execute("INSERT INTO tasks(id,owner_id,body) VALUES ('before',1,'{}')")
        db.execute("INSERT INTO hosts(config) VALUES ('{}'),('{}')")
    command.upgrade(migration, "head")
    with psycopg.connect(empty_dsn) as db:
        assert db.execute("SELECT to_regclass('work_directories')").fetchone()[0]
        assert db.execute("SELECT id FROM tasks").fetchall() == [("before",)]
    command.downgrade(migration, "0006_workers")
    command.upgrade(migration, "head")
    with psycopg.connect(empty_dsn) as db:
        db.execute(
            "INSERT INTO work_directories(host_id,path,identity) VALUES (1,'/app','1:2'),(2,'/app','1:2')"
        )
        db.execute("INSERT INTO agents(host_id,config) VALUES(2,'{}')")
        with pytest.raises(psycopg.errors.ForeignKeyViolation), db.transaction():
            db.execute(
                "INSERT INTO directory_agents(directory_id,host_id,agent_id) VALUES(1,1,1)"
            )
        with pytest.raises(psycopg.errors.ForeignKeyViolation), db.transaction():
            db.execute(
                "INSERT INTO chat_sessions(owner_id,directory_id,host_id,agent_id) VALUES(1,1,1,1)"
            )
    with pytest.raises(Exception, match="拒绝删除"):
        command.downgrade(migration, "0006_workers")


def test_selected_resources_before_assignment(dsn):
    with psycopg.connect(dsn) as db:
        email = db.execute(
            "UPDATE users SET password_hash=%s,quota=0 RETURNING email",
            (hash_password("test-only"),),
        ).fetchone()[0]
    with TestClient(create_app(dsn, Fake()), headers={"X-Lumine": "agent"}) as c:
        c.post(
            "/api/v1/auth/login", json={"email": email, "password": "test-only"}
        ).raise_for_status()
        task = c.post("/api/tasks", json=dict(PARAMS, agent_id=1, host_id=1)).json()
        for run in [False, True]:
            if run:
                c.post("/api/tasks/" + task["id"] + "/run", json={}).raise_for_status()
            row = c.get("/api/tasks?host=1&agent=1").json()["tasks"][0]
            assert row["host_id"] == row["agent_id"] == 1
            assert row["requested_host_id"] == row["requested_agent_id"] == 1
            assert row["actual_host_id"] is row["actual_agent_id"] is None
            detail = c.get("/api/tasks/" + task["id"]).json()
            assert detail["requested_host_id"] == detail["requested_agent_id"] == 1
            assert detail["actual_host_id"] is detail["actual_agent_id"] is None
        assert c.get("/api/sessions").is_success


def test_stream_does_not_publish_split_secrets(monkeypatch):
    from lumine.chat_stream import StreamFilter

    monkeypatch.setenv("LUMINE_TEST_TOKEN", "literal-private")
    for fragments, sensitive in [
        (["api_", "key=", "TESTONLY", "00000"], "TESTONLY"),
        (["header: BEA", "RER ", "authvalue"], "authvalue"),
        (["s", "k-", "not-a-real-key"], "not-a-real-key"),
        (["li", "teral-", "private"], "literal"),
        (["-----BE", "GIN PRIVATE KEY-----", "material"], "material"),
    ]:
        stream = StreamFilter()
        preview = "".join(stream.text(x) for x in fragments)
        assert sensitive not in preview and "[已隐藏]" in preview
    stream = StreamFilter()
    assert stream.text("早上好 li") + stream.text("st!") == "早上好 list!"
