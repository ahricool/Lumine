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


def test_cache_claims_and_migration(empty_dsn, migration):
    from psycopg.rows import dict_row

    from lumine import native_cache
    from lumine.native import Target

    command.upgrade(migration, "0008_native")
    with psycopg.connect(empty_dsn) as db:
        db.execute("INSERT INTO hosts(config) VALUES ('{}')")
        db.execute("INSERT INTO agents(host_id,config) VALUES(1,'{}')")
        db.execute(
            "INSERT INTO work_directories(host_id,path,identity) VALUES (1,'/root/project','1:2')"
        )
        db.execute(
            "INSERT INTO directory_agents(directory_id,host_id,agent_id) VALUES(1,1,1)"
        )
    command.upgrade(migration, "head")
    body = Target(directory_id=1, agent_id=1)
    data = {"sessions": [{"thread": "a"}]}
    with psycopg.connect(empty_dsn, row_factory=dict_row) as db:
        first, _ = native_cache.claim(db, body, False)
        assert not native_cache.claim(db, body, False)
        second, _ = native_cache.claim(db, body, True)
        native_cache.publish(db, body, second, data)
        native_cache.publish(db, body, first, {"sessions": []})
        snapshot = native_cache.snapshot(db, body, None)
        assert snapshot["payload"] == data
        assert not native_cache.claim(db, body, False)
        token, _ = native_cache.claim(db, body, True)
        native_cache.publish(db, body, token, data)
        assert native_cache.snapshot(db, body, snapshot["version"])["payload"] is None
    command.downgrade(migration, "0008_native")
    with psycopg.connect(empty_dsn) as db:
        assert db.execute("SELECT to_regclass('native_cache')").fetchone() == (None,)
        assert db.execute("SELECT count(*) FROM directory_agents").fetchone() == (1,)


@pytest.fixture
def cache_store(dsn):
    from lumine.store import Store

    store = Store(dsn)
    with store.session() as db:
        db.execute("INSERT INTO hosts(config) VALUES ('{}')")
        db.execute("INSERT INTO agents(host_id,config) VALUES(1,'{}')")
        db.execute(
            "INSERT INTO work_directories(host_id,path,identity) VALUES (1,'/root/project','1:2')"
        )
        db.execute(
            "INSERT INTO directory_agents(directory_id,host_id,agent_id) VALUES(1,1,1)"
        )
    return store


def test_cache_prune_obeys_order_even_if_index_is_unchanged(cache_store):
    from uuid import uuid4

    from lumine import native_cache
    from lumine.native import Read, Target

    index = Target(directory_id=1, agent_id=1)
    page = Read(**index.model_dump(), thread=uuid4())
    with cache_store.session() as db:
        # The list started first, but an open by direct URL completed first.
        listing, _ = native_cache.claim(db, index, True)
        detail, _ = native_cache.claim(db, page, True)
        native_cache.publish(db, page, detail, {"messages": []})
        native_cache.publish(db, index, listing, {"sessions": []})
        assert native_cache.snapshot(db, page, None)
        # The next successful list confirms removal, even if the list is identical.
        listing, _ = native_cache.claim(db, index, True)
        native_cache.publish(db, index, listing, {"sessions": []})
        assert not native_cache.snapshot(db, page, None)


def test_cache_http_misses_share_worker_read(cache_store, monkeypatch):
    import asyncio

    from lumine import native

    body = native.Target(directory_id=1, agent_id=1)
    monkeypatch.setattr(native, "target", lambda *args: ({}, "test-link"))
    calls = []

    async def exchange(*args):
        calls.append(1)
        await asyncio.sleep(0.15)
        return {"sessions": []}

    monkeypatch.setattr(native, "exchange", exchange)

    async def run():
        return await asyncio.gather(
            *(native.http_page(cache_store, 1, body, True) for _ in range(3))
        )

    assert asyncio.run(run()) == [{"sessions": []}] * 3
    assert len(calls) == 1


def test_cancelled_cache_read_allows_immediate_retry(cache_store, monkeypatch):
    import asyncio

    from lumine import native, native_cache

    body = native.Target(directory_id=1, agent_id=1)
    monkeypatch.setattr(native, "target", lambda *args: ({}, "test-link"))

    async def interrupted(*args):
        raise asyncio.CancelledError

    monkeypatch.setattr(native, "exchange", interrupted)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(native.refresh(cache_store, 1, body))
    with cache_store.session() as db:
        assert native_cache.claim(db, body, False)
