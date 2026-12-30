import asyncio
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from pydantic import ValidationError

from lumine import native_cli
from lumine.native import Selection
from lumine.project_tools import ProjectError, validate


@pytest.mark.parametrize("engine", ["agy", "claude"])
def test_native_options(tmp_path, monkeypatch, engine):
    cli = Path(__file__).with_name("stream_cli.py").resolve()
    monkeypatch.setenv("LLM_CLI_" + engine.upper() + "_PATH", str(cli))
    monkeypatch.setenv("HOME", str(tmp_path))

    def call(op, **kw):
        msg = dict(
            op=op,
            engine=engine,
            timeout=8,
            project=dict(validate(str(tmp_path.resolve()), True), write=op == "send"),
            **kw,
        )
        return asyncio.run(native_cli.perform(msg, None, asyncio.Event(), None, {}))

    models = call("models")["models"]
    assert not (tmp_path / "native-rsi.txt").exists()
    if engine == "agy":
        assert models[0]["efforts"] == ["high", "low"] and not models[0]["fast"]
        assert not models[1]["efforts"]
        choice = {"model": "gemini", "effort": "low"}
    else:
        assert models[0]["fast"] and models[0]["label"] == "Test Opus"
        choice = {"model": "opus", "effort": "high", "fast": True}
        (tmp_path / "no-fast").touch()
        with pytest.raises(ProjectError, match="未启用 Fast"):
            call("send", client_id=str(uuid4()), content="blocked", selection=choice)
        (tmp_path / "no-fast").unlink()
    with pytest.raises(ProjectError):
        call(
            "send",
            client_id=str(uuid4()),
            content="invalid",
            selection=dict(choice, effort="max"),
        )
    assert not (tmp_path / "native-rsi.txt").exists()
    assert call("send", client_id=str(uuid4()), content="LAB_MODELS", selection=choice)[
        "thread"
    ]


def test_reject_arbitrary_flags():
    for args in (
        {"model": "--settings"},
        {"model": "m", "effort": "-v"},
        {"model": "m", "fast": "true"},
        {"model": "m", "cli": "x"},
    ):
        with pytest.raises(ValidationError):
            Selection(**args)


def test_model_preferences_migration(migration):
    command.upgrade(migration, "head")
    command.downgrade(migration, "0016_retire_chats")
    command.upgrade(migration, "head")


def test_model_preference_owner_and_replayed_receipt(dsn, monkeypatch):
    from types import SimpleNamespace

    from psycopg.types.json import Jsonb

    from lumine import native
    from lumine.bridge import Link
    from lumine.resources import Host
    from lumine.store import Store

    store = Store(dsn)
    token = uuid4().hex
    monkeypatch.setenv("LUMINE_RESOURCE_MODELS_TOKEN", token)
    host = Host(reference="MODELS", name="Models", runtime="codex", transport="worker")
    with store.connect() as db:
        db.execute("INSERT INTO hosts(config) VALUES(%s)", (Jsonb(host.model_dump()),))
        db.execute(
            "INSERT INTO users(email,username,role) VALUES ('b@local','b','admin')"
        )
        db.execute(
            "INSERT INTO work_directories(host_id,path,identity) VALUES(1,'/tmp/project','1:2')"
        )
    link = Link(store, 1)
    assert link.attach("Bearer " + token, "2", "2.14.0", instance=token * 2)
    link.accept(
        {"type": "health", "data": {"projects": True, "engines": {"agy": "1.6.5"}}}
    )
    with store.connect() as db:
        db.execute("INSERT INTO directory_agents VALUES(1,1,1)")
    target = native.Target(directory_id=1, agent_id=1)
    send = native.Send(
        **target.model_dump(),
        client_id=uuid4(),
        content="test",
        selection=Selection(model="gemini", effort="low"),
    )
    for body, op in [(target, "models"), (send, "send")]:
        with pytest.raises(ValueError, match="2.15.0"):
            native.prepare(store, 1, body, op)
    with store.connect() as db:
        db.execute("UPDATE worker_links SET version='2.15.0'")
    read = native.Read(**target.model_dump(), thread=uuid4())
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(store=store)))
    for unbind in (False, True):
        send.client_id = uuid4()
        _, route, _, packet = native.prepare(store, 1, send, "send")
        assert native.dispatchable(store, link.session, packet, route)
        if unbind:
            with store.connect() as db:
                db.execute("DELETE FROM directory_agents")
        reply = {
            "id": packet["id"],
            "client_id": str(send.client_id),
            "data": {"thread": str(read.thread)},
        }
        assert native.record(link, reply)
        assert not native.record(link, reply)
        if not unbind:
            assert (
                native.preference(request, {"uid": 1}, read)["selection"]
                == send.selection.model_dump()
            )
            assert native.preference(request, {"uid": 2}, read)["selection"] is None
    with store.connect() as db:
        assert db.execute("SELECT FROM native_model_preferences").fetchone() is None
        assert db.execute("SELECT FROM native_permits").fetchone() is None
