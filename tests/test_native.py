"""Native session boundaries. No external provider or user profile required."""

from fastapi.testclient import TestClient

from lumine.api import create_app


def test_old_session_routes_removed(dsn):
    app = create_app(dsn)
    with TestClient(app) as client:
        paths = client.get("/openapi.json").json()["paths"]
        assert not any(p.startswith("/api/sessions") for p in paths)
        assert "/api/native/list" in paths


def test_native_controller_and_outbound_worker(dsn, tmp_path, monkeypatch):
    import json
    from pathlib import Path
    from urllib.parse import urlencode
    from uuid import uuid4

    import psycopg
    import pytest
    from lab import lab, port
    from websockets.exceptions import ConnectionClosed, InvalidStatus
    from websockets.sync.client import connect

    root = tmp_path.resolve()
    monkeypatch.setenv("HOME", str(root))
    repo = root / "repo"
    repo.mkdir()
    (repo / "README.md").write_text("readback")
    with lab(
        dsn,
        port(),
        2,
        real_cli=Path(__file__).with_name("chat_cli.py").resolve(),
        project_roots=str(root),
    ) as (c, _, _):

        def post(route, **data):
            r = c.post("/api/" + route, json=data, timeout=20)
            assert r.is_success, r.text
            if route == "native/send":
                return json.loads(r.text.strip().splitlines()[-1])
            return r.json()

        def register(folder):
            return {
                "directory_id": post(
                    "directories", host_id=2, path=str(folder), agent_ids=[2]
                )["id"],
                "agent_id": 2,
            }

        origin = str(c.base_url).rstrip("/")
        uid = c.get("/api/v1/auth/status").json()["user"]["uid"]

        def watch(params, source=origin, account=uid):
            return connect(
                origin.replace("http", "ws")
                + "/api/native/watch?"
                + urlencode(dict(params, uid=account)),
                origin=source,
                additional_headers={"Cookie": "session=" + c.cookies["session"]},
                proxy=None,
            )

        target = register(repo)
        # Pre-upgrade rows contain a device/inode pair and may have a cached error.
        with psycopg.connect(dsn) as db:
            db.execute(
                """UPDATE work_directories SET identity='101:12345',
                error='目录身份变化，请核对项目' WHERE id=%s""",
                (target["directory_id"],),
            )
        repo.rename(root / "previous")
        repo.mkdir()
        assert not post("native/list", **target)["sessions"]
        assert not post(f"directories/{target['directory_id']}/validate")["reason"]
        (repo / "README.md").write_text("readback")
        # The encrypted relay cannot carry this packet. No turn was dispatched.
        oversized = post(
            "native/send", **target, client_id=str(uuid4()), content="字" * 1_000_000
        )
        assert "转发容量" in oversized["error"]
        assert not c.get("/api/native/permits").json()
        models = post("native/models", **target)["models"]
        assert models[0]["fast"] and models[0]["efforts"] == ["high"]
        assert not post("native/list", **target)["sessions"]
        selection = {"model": "lab-model", "effort": "high", "fast": True}
        for invalid in (
            {"model": "missing"},
            {"model": "lab-basic", "fast": True},
            {"model": "lab-model", "effort": "unknown"},
        ):
            assert "error" in post(
                "native/send",
                **target,
                client_id=str(uuid4()),
                content="invalid",
                selection=invalid,
            )
        assert not c.get("/api/native/permits").json()
        token = str(uuid4())
        first = post(
            "native/send",
            **target,
            client_id=token,
            content="UNIQUE_NATIVE_TEXT",
            selection=selection,
        )
        assert "thread" in first, first
        assert "error" in post(
            "native/send", **target, client_id=token, content="UNIQUE_NATIVE_TEXT"
        )
        sessions = post("native/list", **target)["sessions"]
        assert len(sessions) == 1 and sessions[0]["thread"] == first["thread"]
        chosen = dict(target, thread=first["thread"])
        one = post("native/read", **chosen)
        assert [m["content"] for m in one["messages"]] == [
            "UNIQUE_NATIVE_TEXT",
            "读取项目文件中…\n\nreadback",
        ]
        assert post("native/preference", **chosen)["selection"] == selection
        assert (
            post("native/preference", **target, thread=str(uuid4()))["selection"]
            is None
        )
        second = post(
            "native/send",
            **chosen,
            client_id=str(uuid4()),
            content="second",
            selection=None,
        )
        assert post("native/preference", **chosen)["selection"] is None
        assert second == first
        two = post("native/read", **chosen, revision=one["session"]["revision"])
        assert len(two["messages"]) == 4
        assert post("native/read", **chosen, revision=two["session"]["revision"])[
            "unchanged"
        ]
        # Complete requests span several encrypted notifications in both directions.
        long_text = "原生内容" * 5000
        assert (
            post("native/send", **chosen, client_id=str(uuid4()), content=long_text)
            == first
        )
        assert post("native/read", **chosen)["messages"][-2]["content"] == long_text
        other = register(root)
        assert (
            c.post(
                "/api/native/read", json=dict(other, thread=first["thread"])
            ).status_code
            == 409
        )
        assert c.get("/api/sessions").status_code == 404
        with psycopg.connect(dsn) as db:
            for table in [
                "tasks",
                "task_runs",
                "native_permits",
            ]:
                assert db.execute("SELECT count(*) FROM " + table).fetchone() == (0,), (
                    table
                )
            assert not db.execute(
                "SELECT FROM audit_logs WHERE details::text LIKE '%UNIQUE_NATIVE_TEXT%'"
            ).fetchall()

        # The most recent native page and list are disposable DB snapshots.
        with psycopg.connect(dsn) as db:
            cached = db.execute(
                "SELECT thread FROM native_cache WHERE directory_id=%s AND agent_id=2",
                (target["directory_id"],),
            ).fetchall()
            assert {r[0] for r in cached} == {"", first["thread"]}

        # Another process appends directly to the Agent's store, without a timestamp change.
        dest = root / ".fixture-history" / (first["thread"] + ".json")
        transcript = json.loads(dest.read_text())
        transcript["turns"].append(
            {"items": [{"type": "agentMessage", "text": "external terminal reply"}]}
        )
        dest.write_text(json.dumps(transcript))
        with (
            pytest.raises(InvalidStatus),
            watch(chosen, source="https://unrelated.invalid"),
        ):
            raise AssertionError("cross-origin subscription accepted")
        with watch(chosen, account=uid + 1) as wrong, pytest.raises(ConnectionClosed):
            wrong.recv(timeout=5)
        with watch(chosen) as stream:
            # The first frame is from PostgreSQL, even when already stale.
            assert (
                json.loads(stream.recv(timeout=5))["messages"][-2]["content"]
                == long_text
            )
            updated = json.loads(stream.recv(timeout=8))
            assert updated["messages"][-1]["content"] == "external terminal reply"
        with watch(dict(chosen, known=updated["version"])) as stream:
            with pytest.raises(TimeoutError):
                stream.recv(timeout=0.3)
            # Reconnecting with the current version suppresses a duplicate
            # frame, but the same connection still receives the next change.
            transcript["turns"].append(
                {"items": [{"type": "agentMessage", "text": "second update"}]}
            )
            dest.write_text(json.dumps(transcript))
            assert (
                post("native/read?prefer_cache=true", **chosen)["messages"][-1][
                    "content"
                ]
                == "external terminal reply"
            )
            stream.send("refresh")
            assert (
                json.loads(stream.recv(timeout=5))["messages"][-1]["content"]
                == "second update"
            )
            # Manual recovery must answer even without a new transcript version.
            stream.send("refresh")
            assert (
                json.loads(stream.recv(timeout=3))["messages"][-1]["content"]
                == "second update"
            )
        latest = post("native/read", **chosen, revision=two["session"]["revision"])
        assert latest["messages"][-1]["content"] == "second update"
        # An approval is scoped to the current user, binding, call and one question.
        message = dict(chosen, client_id=str(uuid4()), content="LAB_APPROVE")
        with c.stream("POST", "/api/native/send", json=message, timeout=20) as stream:
            lines = (json.loads(line) for line in stream.iter_lines() if line.strip())
            prompt = next(r["prompt"] for r in lines if "prompt" in r)
            control = dict(
                target,
                client_id=message["client_id"],
                token=prompt["token"],
                choice="deny",
            )
            for wrong in (
                dict(control, client_id=str(uuid4())),
                dict(control, **other),
            ):
                assert c.post("/api/native/answer", json=wrong).status_code == 403
            assert post("native/answer", **control)["accepted"]
            second_prompt = next(r["prompt"] for r in lines if "prompt" in r)
            assert c.post("/api/native/answer", json=control).status_code == 409
            assert post(
                "native/answer",
                **dict(
                    control,
                    token=second_prompt["token"],
                    choice="answer",
                    text=long_text,
                ),
            )["accepted"]
            assert list(lines)[-1] == first
        assert post("native/read", **chosen)["messages"][-1]["content"].endswith(
            "decline " + long_text
        )
        assert c.post("/api/native/answer", json=control).status_code == 403
        message = dict(chosen, client_id=str(uuid4()), content="LAB_STEER")
        with c.stream("POST", "/api/native/send", json=message, timeout=20) as stream:
            lines = (json.loads(line) for line in stream.iter_lines() if line.strip())
            assert next(lines).get("ready")
            extra = dict(
                target,
                client_id=message["client_id"],
                message_id=str(uuid4()),
                content=long_text,
            )
            for wrong in (dict(extra, client_id=str(uuid4())), dict(extra, **other)):
                assert c.post("/api/native/steer", json=wrong).status_code == 403
            assert (
                c.post("/api/native/steer", json=dict(extra, content=" ")).status_code
                == 409
            )
            wrong_thread = dict(extra, thread=str(uuid4()))
            assert c.post("/api/native/steer", json=wrong_thread).status_code == 403
            assert post("native/steer", **extra)["accepted"]
            watch_turn = dict(chosen, client_id=message["client_id"])
            snapshot = post("native/preview", **watch_turn)
            assert snapshot["ready"]
            assert snapshot["questions"][0]["content"] == "LAB_STEER"
            assert "读取项目文件中" in snapshot["questions"][0]["replies"][0]["content"]
            assert snapshot["questions"][1]["content"] == long_text
            assert post("native/preview", **watch_turn, known=snapshot["version"]) == {
                "unchanged": True
            }
            for wrong in (
                dict(watch_turn, client_id=str(uuid4())),
                dict(watch_turn, thread=str(uuid4())),
                dict(watch_turn, **other),
            ):
                assert c.post("/api/native/preview", json=wrong).status_code == 403
            (permit,) = c.get("/api/native/permits").json()
            assert permit.pop("elapsed_ms") >= 0
            assert permit == dict(
                chosen,
                id=message["client_id"],
                review=False,
                remind_after=3600,
                own=True,
                stopping=False,
            )
            assert c.post("/api/native/steer", json=extra).status_code == 409
            extra.update(message_id=str(uuid4()), content="two")
            assert post("native/steer", **extra)["accepted"]
            assert list(lines)[-1] == first
        assert not c.get("/api/native/permits").json()
        assert c.post("/api/native/steer", json=extra).status_code == 403
        assert c.post("/api/native/preview", json=watch_turn).status_code == 403
        history = post("native/read", **chosen)["messages"]
        assert [m["content"] for m in history[-4:-1]] == ["LAB_STEER", long_text, "two"]
        assert history[-1]["content"].endswith(long_text + " + two")
        # Verify the runtime retains only the session permit after a lost write.
        failed = str(uuid4())
        assert "error" in post(
            "native/send", **chosen, client_id=failed, content="LAB_LOST"
        )
        held = c.get("/api/native/permits").json()
        assert held == [dict(chosen, id=failed, review=True, own=True, stopping=False)]
        independent = post(
            "native/send", **target, client_id=str(uuid4()), content="independent"
        )
        assert independent["thread"] != chosen["thread"]
        assert not post("native/read", **target, **independent)["busy"]
        (dest.parent / (independent["thread"] + ".json")).unlink()
        assert c.get("/api/native/permits").json() == held
        assert (
            "待核对"
            in post(
                "native/send", **chosen, client_id=str(uuid4()), content="no replay"
            )["error"]
        )
        assert (
            c.post(
                "/api/native/confirm", json=dict(other, client_id=failed)
            ).status_code
            == 403
        )
        assert post("native/confirm", **target, client_id=failed)["confirmed"]
        assert not c.get("/api/native/permits").json()
        # When a CLI removes a session, remove its cached detail together with the index entry.
        dest.unlink()
        assert post("native/list", **target)["sessions"] == []
        with psycopg.connect(dsn) as db:
            assert db.execute(
                "SELECT thread FROM native_cache WHERE directory_id=%s",
                (target["directory_id"],),
            ).fetchall() == [("",)]
        # An open subscription must lose access too, not just new requests.
        with watch(target) as stream:
            assert json.loads(stream.recv(timeout=5))["sessions"] == []
            post(
                "directories/" + str(target["directory_id"]),
                host_id=2,
                path=str(repo),
                agent_ids=[],
            )
            stream.send("refresh")
            assert "解除" in json.loads(stream.recv(timeout=5))["error"]
            with pytest.raises(ConnectionClosed):
                stream.recv(timeout=5)
        assert c.post("/api/native/read", json=chosen).status_code == 409
        with psycopg.connect(dsn) as db:
            assert not db.execute(
                "SELECT FROM native_cache WHERE directory_id=%s",
                (target["directory_id"],),
            ).fetchall()


def test_claude_rechecks_cwd_and_appends_without_timestamp(tmp_path, monkeypatch):
    import asyncio
    import json
    import os
    import re
    from uuid import uuid4

    import pytest

    from lumine.native_cli import history
    from lumine.project_tools import ProjectError

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    root = str(tmp_path / "project-a")
    folder = tmp_path / "projects" / re.sub("[^a-zA-Z0-9]", "-", root)
    folder.mkdir(parents=True)
    key = str(uuid4())
    path = folder / (key + ".jsonl")

    def append(role, text, cwd=root):
        with path.open("a") as f:
            print(
                json.dumps(
                    {
                        "sessionId": key,
                        "cwd": cwd,
                        "type": role,
                        "message": {"content": text},
                    }
                ),
                file=f,
            )

    def read(**params):
        return asyncio.run(
            history(
                dict(
                    engine="claude",
                    op="read",
                    thread=key,
                    project={"path": root},
                    **params,
                ),
                tmp_path,
            )
        )

    append("user", "one")
    os.utime(path, (1, 1))
    first = read()
    assert first["session"]["updated_at"] == "1970-01-01T00:00:01+00:00"
    unchanged = read(revision=first["session"]["revision"])
    assert unchanged["unchanged"] and "messages" not in unchanged["session"]
    # Claude's process can change status without appending to the transcript.
    processes = tmp_path / "sessions"
    processes.mkdir()
    info = processes / "current.json"
    info.write_text(
        json.dumps(
            {"sessionId": key, "cwd": root, "pid": os.getpid(), "status": "busy"}
        )
    )
    assert read(revision=first["session"]["revision"])["session"]["state"] == "running"
    info.unlink()
    assert (
        read(revision=first["session"]["revision"])["session"]["state"] == "completed"
    )
    append(
        "assistant",
        [{"type": "text", "text": "two"}, {"type": "thinking", "thinking": "private"}],
    )
    assert (
        read(revision=first["session"]["revision"])["messages"][-1]["content"] == "two"
    )
    append("user", "other", str(tmp_path / "project_a"))
    with pytest.raises(ProjectError):
        read()


def test_agy_uses_steps_and_status_even_in_same_second(tmp_path, monkeypatch):
    import json
    import sqlite3
    from uuid import uuid4

    from lumine.native_cli import agy_index

    monkeypatch.setenv("HOME", str(tmp_path))
    root = tmp_path / "project"
    index = tmp_path / ".gemini/antigravity-cli/conversation_summaries.db"
    index.parent.mkdir(parents=True)
    with sqlite3.connect(index) as db:
        db.execute("""CREATE TABLE conversation_summaries(conversation_id,title,preview,last_modified_time,
                workspace_uris,status,step_count,nesting_depth,parent_conversation_id)""")
        db.execute(
            "INSERT INTO conversation_summaries VALUES(?,'test','','2026-12-20 00:00:00',?,'RUNNING',2,0,'')",
            (str(uuid4()), json.dumps([root.as_uri()])),
        )
        db.commit()
        old = agy_index(str(root))[0]
        assert old["updated_at"] == "2026-12-20T00:00:00+00:00"
        assert old["state"] == "running"
        assert not agy_index(str(tmp_path))
        db.execute("UPDATE conversation_summaries SET status='IDLE',step_count=3")
        db.commit()
        new = agy_index(str(root))[0]
        assert new["state"] == "completed" and new["revision"] != old["revision"]
        db.execute("""UPDATE conversation_summaries
                      SET last_modified_time='2026-12-20T08:00:00+08:00'""")
        db.commit()
        assert agy_index(str(root))[0]["updated_at"] == old["updated_at"]
        db.execute(
            "UPDATE conversation_summaries SET workspace_uris=?",
            (json.dumps([root.as_uri(), tmp_path.as_uri()]),),
        )
        db.commit()
        assert not agy_index(str(root))


def test_claude_orders_by_visible_activity_not_file_writes(tmp_path, monkeypatch):
    import asyncio
    import json
    import os
    import re
    from uuid import uuid4

    from lumine.native_cli import history

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    root = str(tmp_path / "project")
    folder = tmp_path / "projects" / re.sub("[^a-zA-Z0-9]", "-", root)
    folder.mkdir(parents=True)
    old, recent = str(uuid4()), str(uuid4())

    def append(key, timestamp, text, role="user", **extra):
        record = dict(
            sessionId=key,
            cwd=root,
            type=role,
            timestamp=timestamp,
            message={"content": text},
            **extra,
        )
        with (folder / f"{key}.jsonl").open("a") as f:
            print(json.dumps(record), file=f)

    def fetch(**params):
        request = dict(engine="claude", project={"path": root}, **params)
        return asyncio.run(history(request, tmp_path))

    append(recent, "2026-12-01T00:00:00Z", "question")
    append(recent, "2026-12-07T04:05:08Z", "reply", "assistant")
    append(recent, "2026-12-02T00:00:00Z", "older entry")
    append(old, "2026-12-07T12:05:07.904+08:00", "old")
    later = "2026-12-24T07:33:15Z"
    append(old, later, "metadata", "cost-state")
    append(old, later, "hidden", isMeta=True)
    append(old, later, "other", isSidechain=True)
    append(old, later, [{"type": "tool_result"}])
    append(old, later, '{"worker_result":{}}')
    append(old, later, "   ")
    append(old, "bad timestamp", "undated")
    os.utime(folder / f"{recent}.jsonl", (1, 1))

    rows = fetch(op="list")["sessions"]
    assert [r["thread"] for r in rows] == [recent, old]
    assert rows[1]["updated_at"] == "2026-12-07T04:05:07.904000+00:00"
    assert fetch(op="read", thread=old)["session"] == rows[1]

    append(old, later, "metadata", "api-request-route")
    refreshed = fetch(op="list")["sessions"][1]
    assert refreshed["updated_at"] == rows[1]["updated_at"]
    assert refreshed["revision"] != rows[1]["revision"]

    append(old, later, "new reply", "assistant")
    first = fetch(op="list")["sessions"][0]
    assert first["thread"] == old
    assert first["updated_at"] == "2026-12-24T07:33:15+00:00"
    assert first["revision"] != rows[1]["revision"]


def test_codex_external_turn_state(tmp_path, monkeypatch):
    """A separate app-server sees an active terminal as notLoaded/interrupted."""
    import asyncio
    import fcntl
    import json
    import sqlite3
    from pathlib import Path
    from uuid import uuid4

    import pytest

    from lumine.native_cli import history
    from lumine.project_tools import ProjectError

    home = tmp_path / ".codex"
    store = tmp_path / ".fixture-history"
    store.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.delenv("CODEX_SQLITE_HOME", raising=False)
    root = str(tmp_path.resolve())
    key, other = str(uuid4()), str(uuid4())
    locks = home / "thread-writer-locks"
    locks.mkdir(parents=True)
    sessions = home / "sessions"
    sessions.mkdir()
    for thread in (key, other):
        path = sessions / f"rollout-{thread}.jsonl"
        path.touch()
        row = {
            "id": thread,
            "cwd": root,
            "updatedAt": 1,
            "path": str(path),
            "status": {"type": "notLoaded"},
            "turns": [{"status": "interrupted", "items": []}],
        }
        (store / f"{thread}.json").write_text(json.dumps(row))
    index = home / "thread_history_1.sqlite"
    with sqlite3.connect(index) as db:
        db.execute("CREATE TABLE thread_turns(thread_id,rollout_ordinal,status)")
        db.executemany(
            "INSERT INTO thread_turns VALUES(?,?,?)",
            [(key, 10, "inProgress"), (key, 1, "completed"), (other, 1, "completed")],
        )

    def fetch(op="read", **kw):
        request = dict(
            engine="codex",
            op=op,
            path=str(Path(__file__).with_name("chat_cli.py")),
            project={"path": root, "write": False, "identity": "fixture"},
            **kw,
        )
        if op != "list":
            request["thread"] = key
        return asyncio.run(history(request, root))

    def states():
        return {r["thread"]: r["state"] for r in fetch("list")["sessions"]}

    with (locks / f"{key}.lock").open("w") as writer:
        fcntl.flock(writer, fcntl.LOCK_EX)
        assert states() == {key: "running", other: "completed"}
        current = fetch()["session"]
        assert current["state"] == "running"
        assert fetch(revision=current["revision"])["session"]["state"] == "running"
        with pytest.raises(ProjectError, match="正在执行"):
            fetch("send")
    assert states()[key] == "interrupted"
    for status in ("failed", "completed"):
        with sqlite3.connect(index) as db:
            db.execute(
                "UPDATE thread_turns SET status=? WHERE rollout_ordinal=10", (status,)
            )
        assert states()[key] == status
        assert fetch(revision=current["revision"])["session"]["state"] == status
    assert fetch("send") == {}

    # The CLI can report a new turn before the index and rollout revision advance.
    path = store / f"{key}.json"
    saved = path.read_text()
    active = json.loads(saved)
    active["turns"] = [{"status": "inProgress", "items": []}]
    path.write_text(json.dumps(active))
    running = fetch()["session"]
    assert running["state"] == "running"
    refreshed = fetch(revision=running["revision"])
    assert refreshed["unchanged"] and refreshed["session"]["state"] == "running"
    with pytest.raises(ProjectError, match="正在执行"):
        fetch("send")
    path.write_text(saved)

    # The SQLite directory may be separate from the CLI home. If it becomes
    # inaccessible, an unloaded thread is not evidence the turn completed.
    index.rename(tmp_path / index.name)
    assert states()[key] == "unknown"
    assert fetch(revision=current["revision"])["session"]["state"] == "unknown"
    monkeypatch.setenv("CODEX_SQLITE_HOME", str(tmp_path))
    assert states()[key] == "completed"

    # Item timestamps use milliseconds. Older Codex versions supply only
    # turn boundaries in seconds, and some archived items have neither.
    active["turns"] = [
        {
            "startedAt": 100,
            "completedAt": 800,
            "items": [
                {"type": "userMessage", "content": [{"type": "text", "text": "q"}]},
                {"type": "agentMessage", "text": "a", "completedAtMs": 150250},
                {"type": "agentMessage", "text": "b", "startedAtMs": 200000},
                {"type": "agentMessage", "text": "c"},
            ],
        }
    ]
    path.write_text(json.dumps(active))
    assert [m["created_at"] for m in fetch()["messages"]] == [
        "1970-01-01T00:01:40+00:00",
        "1970-01-01T00:02:30.250000+00:00",
        "1970-01-01T00:03:20+00:00",
        "1970-01-01T00:13:20+00:00",
    ]


def test_agy_finished_while_worker_is_still_reaping(tmp_path, monkeypatch):
    import asyncio
    from uuid import uuid4

    from lumine import native_cli

    key = str(uuid4())
    request = {
        "engine": "agy",
        "op": "read",
        "thread": key,
        "path": "agy",
        "directory_id": 1,
        "agent_id": 2,
        "project": {"path": str(tmp_path)},
    }

    def index(root):
        return [native_cli.session(key, "chat", "", revision="final-idle")]

    async def load(*args):
        return [native_cli.message("assistant", "final reply")]

    monkeypatch.setattr(native_cli, "agy_index", index)
    monkeypatch.setattr(native_cli, "agy_load", load)
    executing = {str(uuid4()): dict(request, thread=None, native_id=key)}
    first = asyncio.run(native_cli.history(request, tmp_path, executing))
    assert first["unchanged"] and first["session"]["state"] == "running"
    request["revision"] = first["session"]["revision"]
    final = asyncio.run(native_cli.history(request, tmp_path, {}))
    assert final["session"]["state"] == "completed"
    assert final["messages"][-1]["content"] == "final reply"


def test_agy_abandoned_turn_can_load_and_resume(tmp_path, monkeypatch):
    import asyncio
    import json
    import sqlite3
    import subprocess
    import sys
    from uuid import uuid4

    import pytest

    from lumine import native_cli

    key = str(uuid4())
    monkeypatch.setenv("HOME", str(tmp_path))
    home = tmp_path / ".gemini/antigravity-cli"
    (home / "conversations").mkdir(parents=True)
    with sqlite3.connect(home / "conversation_summaries.db") as db:
        db.execute("""CREATE TABLE conversation_summaries(conversation_id,title,preview,last_modified_time,
                workspace_uris,status,step_count,nesting_depth,parent_conversation_id)""")
        db.execute(
            "INSERT INTO conversation_summaries VALUES(?,'test','','2026-12-20 00:00:00',?,'CASCADE_RUN_STATUS_RUNNING',1025,0,'')",
            (key, json.dumps([tmp_path.as_uri()])),
        )
    path = home / "conversations" / f"{key}.db"
    request = {
        "engine": "agy",
        "thread": key,
        "path": "agy",
        "directory_id": 1,
        "project": {"path": str(tmp_path)},
    }

    async def load(*args):
        return [native_cli.message("assistant", "last reply")]

    monkeypatch.setattr(native_cli, "agy_load", load)

    def run(op, active=None):
        params = dict(request, op=op)
        if op == "list":
            params.pop("thread")
        return asyncio.run(native_cli.history(params, tmp_path, active))

    # A separate process owns SQLite's shared locks while the session is open.
    with subprocess.Popen(
        [
            sys.executable,
            "-c",
            """
import sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.execute("PRAGMA journal_mode=WAL")
db.execute("CREATE TABLE steps(idx INTEGER)")
print("ready", flush=True)
sys.stdin.readline()
""",
            str(path),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as proc:
        try:
            assert proc.stdout.readline() == b"ready\n"
            assert run("read")["session"]["state"] == "running"
            with pytest.raises(native_cli.ProjectError, match="正在执行"):
                run("send")
        finally:
            proc.kill()
    assert run("list")["sessions"][0]["state"] == "interrupted"
    page = run("read")
    assert page["session"]["state"] == "interrupted"
    assert page["messages"][0]["content"] == "last reply"
    assert run("send") == {}
    active = {"worker": request}
    assert run("read", active)["session"]["state"] == "running"
    with pytest.raises(native_cli.ProjectError, match="正在执行"):
        run("send", active)


def test_agy_history_reader_is_not_a_running_turn(tmp_path, monkeypatch):
    import asyncio
    from uuid import uuid4

    from lumine import native_cli

    key = str(uuid4())
    request = {"engine": "agy", "path": "agy", "project": {"path": str(tmp_path)}}

    async def exercise():
        opened = asyncio.Event()
        probed = asyncio.Event()
        loop = asyncio.get_running_loop()

        def index(root):
            row = native_cli.session(key, "chat", "")
            if opened.is_set():
                row["state"] = "running"
                loop.call_soon_threadsafe(probed.set)
            else:
                row["state"] = "interrupted"
            return [row]

        async def load(*args):
            opened.set()
            await probed.wait()
            opened.clear()
            return []

        monkeypatch.setattr(native_cli, "agy_index", index)
        monkeypatch.setattr(native_cli, "agy_load", load)
        read = asyncio.create_task(
            native_cli.history(dict(request, op="read", thread=key), tmp_path)
        )
        await opened.wait()
        listing = await native_cli.history(dict(request, op="list"), tmp_path)
        await read
        assert listing["sessions"][0]["state"] == "interrupted"

    asyncio.run(asyncio.wait_for(exercise(), 5))


def test_live_preview_is_bounded_and_preserves_item_boundaries():
    from lumine.native_turn import TurnPreview

    turn = TurnPreview({"client_id": "one", "content": "first", "after_id": 8})
    turn.append("text", "part", after=0, segment=1)
    turn.question("two", "second")
    turn.append("text", " two", after=0, segment=1)
    turn.append("text", "third", after=1, segment=2)
    view = turn.snapshot(None, True)
    assert view["afterId"] == 8
    assert [q["replies"][0]["content"] for q in view["questions"]] == [
        "part two",
        "third",
    ]
    assert not turn.snapshot(view["version"], False)["ready"]
    turn.append("text", "x" * 150_000)
    clipped = turn.snapshot(view["version"], True)
    assert clipped["truncated"]
    assert len(clipped["questions"][-1]["replies"][-1]["content"]) < 96_000
    turn.question("three", "ignored")
    turn.append("text", "omitted", after=2)
    assert turn.snapshot(clipped["version"], True) == {"unchanged": True}
