"""Two control centers, two outbound Workers, ephemeral PG and a simulated CLI."""

import json
import secrets
import shutil
import time
from pathlib import Path
from uuid import uuid4

import httpx
import psycopg
import pytest
from lab import lab, port

from lumine.users import hash_password


def post(client, endpoint, **body):
    response = client.post("/api/" + endpoint, json=body)
    assert response.is_success, (endpoint, response.status_code, response.text[:300])
    return response.json()


def get(client, path):
    return client.get("/api/" + path).raise_for_status().json()


def wait(sample, ready, seconds=15):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = sample()
        if ready(value):
            return value
        time.sleep(0.08)
    pytest.fail(f"timeout: {str(value)[:500]}")


def done(c, task, state="completed"):
    return wait(
        lambda: get(c, "tasks/" + task),
        lambda v: v["state"] == state,
    )


@pytest.fixture
def project(dsn, tmp_path, monkeypatch):
    root = tmp_path.resolve()
    monkeypatch.setenv("HOME", str(root))
    repo = root / "repo"
    repo.mkdir()
    for name in ("README.md", "answer.txt", "schema.json"):
        (repo / name).write_text("fixture-" + name)
    cli = Path(__file__).with_name("chat_cli.py").resolve()
    with lab(dsn, port(), 2, real_cli=cli, project_roots=str(root)) as (
        c,
        workers,
        servers,
    ):
        wait(
            lambda: get(c, "overview")["hosts"],
            lambda hosts: sum(bool(h["health"].get("projects")) for h in hosts) == 2,
        )
        cfg = {
            "host_id": 2,
            "path": str(repo),
            "alias": "repo",
            "agent_ids": [2, 3],
        }
        assert not get(c, "directories")["directories"]
        directory = post(c, "directories", **cfg)["id"]
        yield c, directory, cfg, repo, workers, servers
        for name in ("answer.txt", "schema.json"):
            assert (repo / name).read_text() == "fixture-" + name


def test_directory_shorthand_registration(project, dsn):
    from lumine.projects import check_path

    c, _, cfg, repo, _, _ = project
    sibling = repo.parent / "sibling"
    sibling.mkdir()
    saved = post(c, "directories", **dict(cfg, path="~/repo/../sibling"))
    assert saved["path"] == str(sibling)
    assert not post(c, f"directories/{saved['id']}/validate")["reason"]
    for alias in ("./sibling", "sibling", str(sibling), str(repo / "../sibling")):
        response = c.post("/api/directories", json=dict(cfg, path=alias))
        assert response.status_code == 409 and "已登记" in response.text
    assert post(c, "directories", **dict(cfg, path="~"))["path"] == str(repo.parent)
    with psycopg.connect(dsn) as db:
        db.execute("UPDATE worker_links SET version='2.1.0' WHERE host_id=2")
    response = c.post("/api/directories", json=dict(cfg, path="."))
    assert response.status_code == 409 and "升级" in response.text
    assert not post(c, f"directories/{saved['id']}/validate")["reason"]
    for path in ("~/repo", "../repo", "/a/../repo", "/a/./repo"):
        with pytest.raises(ValueError):
            check_path(path)


def test_directory_permissions_and_revoke_before_dispatch(project, dsn):
    c, directory, cfg, repo, _, _ = project
    assert c.post(
        "/api/directories", json=dict(cfg, agent_ids=[4], path=str(repo.parent))
    ).status_code in (403, 409, 422)
    for target in (repo / ".." / "..", repo / ".ssh" / "missing", repo.parent.parent):
        refused = c.post("/api/directories", json=dict(cfg, path=str(target)))
        assert refused.status_code in (403, 409, 422) or refused.json()["reason"]
    with psycopg.connect(dsn) as db:
        password = secrets.token_hex(16)
        uid = db.execute(
            "UPDATE users SET password_hash=%s WHERE role='user' RETURNING id",
            (hash_password(password),),
        ).fetchone()[0]
    with httpx.Client(
        base_url=c.base_url, headers={"X-Lumine": "agent"}, trust_env=False
    ) as guest:
        post(guest, "v1/auth/login", email="guest@localhost.org", password=password)
        assert get(guest, "directories")["directories"] == []
        assert guest.delete(f"/api/directories/{directory}").status_code == 403
        params = {"directory_id": directory, "agent_id": 2}
        assert guest.post("/api/native/list", json=params).status_code in (403, 404)
        post(c, f"users/{uid}/access", resource="hosts", key=2, allowed=True)
        assert post(guest, "native/list", **params)["sessions"] == []
        with psycopg.connect(dsn) as db:
            db.execute(
                """UPDATE hosts SET config=config||'{"maintenance":true}' WHERE id=2"""
            )
        key = post(
            guest,
            "tasks",
            title="test",
            mode="rsi",
            goal="test",
            criteria="test",
            budget=3,
            **params,
        )["id"]
        post(guest, f"tasks/{key}/run")
        assert get(guest, f"tasks/{key}")["state"] == "queued"
        post(c, f"users/{uid}/access", resource="hosts", key=2, allowed=False)
        assert guest.post("/api/native/list", json=params).status_code in (403, 404)
        with psycopg.connect(dsn) as db:
            db.execute(
                """UPDATE hosts SET config=config||'{"maintenance":false}' WHERE id=2"""
            )
        result = wait(
            lambda: get(guest, f"tasks/{key}"),
            lambda t: (
                t["state"] == "failed"
                or "授权" in t.get("stage", "")
                or "权限" in t.get("stage", "")
            ),
        )
        assert result["calls"] == 0


def test_discovered_cli_text_and_directory_rsi(dsn, tmp_path):
    repo = tmp_path.resolve()
    (repo / "README.md").write_text("sandbox transcript")
    paths = {
        k: str(shutil.copy(Path(__file__).with_name("stream_cli.py"), repo / k))
        for k in ("agy", "claude")
    }
    with lab(
        dsn,
        port(),
        real_cli=Path(__file__).with_name("chat_cli.py").resolve(),
        project_roots=str(repo),
        cli_paths=paths,
    ) as (c, _, _):

        def inventory():
            return {
                a["engine"]: a["id"]
                for a in get(c, "overview")["agents"]
                if a["host_id"] == 2
            }

        ids = inventory()
        assert set(ids) == {"agy", "claude", "codex"}
        post(c, "hosts/2/probe")
        assert ids == inventory()
        cfg = {"host_id": 2, "agent_ids": list(ids.values()), "path": str(repo)}
        directory = post(c, "directories", **cfg)["id"]
        for engine in paths:
            params = {
                "title": "test",
                "goal": "test",
                "criteria": "test",
                "budget": 3,
                "agent_id": ids[engine],
            }
            key = post(c, "tasks", mode="direct", **params)["id"]
            post(c, f"tasks/{key}/run")
            task = done(c, key)
            assert task["actual_model"] == engine + "-test"
            run = get(c, f"tasks/{key}/runs")[0]
            assert run["usage"][0]["runtime"] == engine
            assert run["snapshot"]["model_config"]["provider"] == engine
            assert run["snapshot"]["version"] == "2.1.337"
            key = post(c, "tasks", mode="rsi", directory_id=directory, **params)["id"]
            post(c, f"tasks/{key}/run")
            assert done(c, key)["calls"] == 8
            marker = repo / "native-rsi.txt"
            assert marker.read_text() == ("A" if engine == "agy" else "C") * 8
            marker.unlink()
            assert not (repo / "result.txt").exists()
        # A stale form may still include a CLI that the Worker no longer sees.
        post(c, f"directories/{directory}", **dict(cfg, agent_ids=[ids["codex"]]))
        Path(paths["claude"]).unlink()
        assert "claude" not in post(c, "hosts/2/probe")["engines"]
        stale = c.post(f"/api/directories/{directory}", json=cfg)
        assert stale.status_code == 409 and "CLI" in stale.text


def test_sole_cli_removed_and_reinstalled(dsn, tmp_path):
    repo = tmp_path.resolve()
    cli = repo / "fixture"
    shutil.copy(Path(__file__).with_name("stream_cli.py"), cli)
    (repo / "README.md").write_text("fixture")
    with lab(
        dsn,
        port(),
        real_cli=repo / "missing",
        project_roots=str(repo),
        cli_paths={"agy": str(cli)},
    ) as (c, _, _):
        agent = next(a for a in get(c, "overview")["agents"] if a["host_id"] == 2)
        assert agent["engine"] == "agy" and agent["available"]
        cfg = {"host_id": 2, "agent_ids": [agent["id"]], "path": str(repo)}
        d = post(c, "directories", **cfg)["id"]
        target = {"directory_id": d, "agent_id": agent["id"]}
        cli.rename(repo / "removed")
        assert not post(c, "hosts/2/probe")["engines"]
        assert c.post("/api/native/list", json=target).status_code == 409
        (repo / "removed").rename(cli)
        assert post(c, "hosts/2/probe")["engines"] == {"agy": "2.1.337"}
        assert post(c, "native/list", **target)["sessions"] == []


def test_rsi_native_directory_and_approval(project, dsn):
    c, directory, cfg, repo, _, _ = project
    with psycopg.connect(dsn) as db:
        db.execute(
            """UPDATE agents SET config=config||'{"permission":"read","tools":["read_file"]}'
            WHERE id=2"""
        )
    assert next(a for a in get(c, "overview")["agents"] if a["id"] == 2)["available"]
    params = {
        "title": "RSI",
        "mode": "rsi",
        "goal": "LAB_RSI",
        "criteria": "test",
        "budget": 3,
        "agent_id": 2,
        "directory_id": directory,
    }
    target = {"directory_id": directory, "agent_id": 2}
    sent = c.post(
        "/api/native/send",
        json=dict(target, client_id=str(uuid4()), content="before RSI"),
    )
    thread = json.loads(sent.text.strip().splitlines()[-1])["thread"]
    task = post(c, "tasks", **params)
    assert task["host_id"] == cfg["host_id"] and task["project_write"]
    for data in [
        dict(params, mode="direct"),
        dict(params, host_id=3),
        dict(params, agent_id=4),
    ]:
        assert c.post("/api/tasks", json=data).status_code in (403, 409)
    key = task["id"]
    path = "tasks/" + key
    post(c, path + "/run")
    state = wait(
        lambda: get(c, path),
        lambda t: t.get("prompts") or t["state"] in ("failed", "waiting"),
    )
    prompt = state["prompts"][0]
    assert "echo hello" in prompt["detail"]
    assert not post(c, "native/read", **target, thread=thread)["busy"]
    during = c.post(
        "/api/native/send",
        json=dict(target, thread=thread, client_id=str(uuid4()), content="during RSI"),
    )
    assert json.loads(during.text.strip().splitlines()[-1]) == {"thread": thread}
    answer = {
        "request_id": prompt["request_id"],
        "token": prompt["token"],
        "choice": "allow",
    }
    assert (
        c.post(
            "/api/" + path + "/answer", json=dict(answer, token="a" * 32)
        ).status_code
        == 409
    )
    # Check the actual wire size before consuming a pending prompt.
    oversized = dict(answer, choice="answer", text="字" * 1_400_000)
    rejected = c.post("/api/" + path + "/answer", json=oversized)
    assert rejected.status_code == 409 and "传输容量" in rejected.json()["detail"]
    post(c, path + "/answer", **answer)
    assert c.post("/api/" + path + "/answer", json=answer).status_code == 409
    result = done(c, key)
    assert result["actual_model"] == "lab-model"
    assert result["calls"] == 8 and result["history"][0]["best"]["score"] == 85
    assert not result["prompts"]
    assert (repo / "rsi.txt").read_text() == "PEPEPERR"
    sessions = post(c, "native/list", directory_id=directory, agent_id=2)["sessions"]
    assert len(sessions) == 9
    assert not post(c, "native/read", **target, thread=thread)["busy"]


def test_rsi_without_project_uses_native_cli_in_scratch(project, dsn):
    c, _, _, repo, _, _ = project
    with psycopg.connect(dsn) as db:
        db.execute(
            """UPDATE agents SET config=config||'{"model":"old-model"}' WHERE id=2"""
        )
    task = post(
        c,
        "tasks",
        title="scratch",
        mode="rsi",
        agent_id=2,
        goal="scratch",
        criteria="test",
        budget=3,
    )
    post(c, f"tasks/{task['id']}/run")
    result = wait(
        lambda: get(c, "tasks/" + task["id"]),
        lambda t: t["state"] in ("failed", "completed"),
    )
    assert result["state"] == "completed", result.get("error")
    assert result["calls"] == 8 and result["actual_model"] == "lab-model"
    assert "scratch" in str(result["history"][0]["best"])
    assert not (repo / "rsi.txt").exists()


def test_native_parallel_sessions_same_agent(project):
    c, directory, *_ = project
    target = {"directory_id": directory, "agent_id": 2}

    def send(text, **params):
        response = c.post(
            "/api/native/send",
            json=dict(target, content=text, client_id=str(uuid4()), **params),
        )
        return json.loads(response.text.strip().splitlines()[-1])

    def steer(call, content):
        assert post(
            c,
            "native/steer",
            **target,
            client_id=call,
            message_id=str(uuid4()),
            content=content,
        )["accepted"]

    a = send("session A")["thread"]
    b = send("session B")["thread"]
    first, second = str(uuid4()), str(uuid4())
    with c.stream(
        "POST",
        "/api/native/send",
        json=dict(target, thread=a, client_id=first, content="LAB_STEER"),
    ) as stream:
        lines = (json.loads(s) for s in stream.iter_lines() if s.strip())
        assert next(lines).get("ready")
        assert post(c, "native/read", **target, thread=a)["busy"]
        assert not post(c, "native/read", **target, thread=b)["busy"]
        assert "会话" in send("duplicate", thread=a)["error"]
        # The legacy Codex profile uses the same CLI account and native history.
        alias = dict(target, agent_id=3, thread=a)
        duplicate = c.post(
            "/api/native/send",
            json=dict(alias, client_id=str(uuid4()), content="alias"),
        )
        assert "会话" in json.loads(duplicate.text.strip().splitlines()[-1]).get(
            "error", ""
        )
        assert post(c, "native/read", **alias)["busy"]
        with c.stream(
            "POST",
            "/api/native/send",
            json=dict(target, thread=b, client_id=second, content="LAB_STEER"),
        ) as other:
            more = (json.loads(s) for s in other.iter_lines() if s.strip())
            assert next(more).get("ready")
            rows = post(c, "native/list", **target)["sessions"]
            assert {r["thread"] for r in rows if r["state"] == "running"} == {a, b}
            assert "thread" in send("third parallel session")
            steer(first, "a1")
            steer(second, "b1")
            steer(second, "b2")
            assert list(more)[-1] == {"thread": b}
        with c.stream(
            "POST",
            "/api/native/send",
            json=dict(target, client_id=str(uuid4()), content="LAB_STEER"),
        ) as fresh:
            fresh_lines = (json.loads(s) for s in fresh.iter_lines() if s.strip())
            created = next(fresh_lines)["native_id"]
            assert created not in (a, b)
            calls = {row["thread"]: row["id"] for row in get(c, "native/permits")}
            assert calls[a] == first
            assert "会话" in send("duplicate new", thread=created)["error"]
            post(c, "native/stop", **target, client_id=calls[created])
            assert "已停止" in list(fresh_lines)[-1]["error"]
        steer(first, "a2")
        assert list(lines)[-1] == {"thread": a}
    for thread, expected in ((a, "a1 + a2"), (b, "b1 + b2")):
        page = post(c, "native/read", **target, thread=thread)
        assert not page["busy"]
        assert page["messages"][-1]["content"].endswith(expected)
    assert not get(c, "native/permits")


def test_add_creates_work_directory_only_on_registration(project, dsn):
    c, _, cfg, repo, _, _ = project
    target = repo.parent / "new" / "项目"
    body = dict(cfg, path="~/repo/../new/项目")
    refused = c.post("/api/directories", json=dict(body, agent_ids=[4]))
    assert refused.status_code == 409 and not target.parent.exists()
    saved = post(c, "directories", **body)
    assert saved["path"] == str(target) and target.is_dir()
    with psycopg.connect(dsn) as db:
        assert db.execute(
            "SELECT auto_edit FROM work_directories WHERE id=%s", (saved["id"],)
        ).fetchone()[0]
    call = {"directory_id": saved["id"], "agent_id": 2, "content": "LAB_NEW"}
    for count in (1, 2):
        response = c.post("/api/native/send", json=dict(call, client_id=str(uuid4())))
        call["thread"] = json.loads(response.text.strip().splitlines()[-1])["thread"]
        assert (target / "created.txt").read_text() == "x" * count
    (target / "created.txt").unlink()
    target.rmdir()
    assert (
        c.post(f"/api/directories/{saved['id']}/validate", json={}).status_code == 409
    )
    assert not target.exists()
    assert c.post("/api/directories", json=body).status_code == 409
    assert not target.exists()


def test_directory_upgrade_does_not_opt_existing_projects_in(dsn, migration):
    from alembic import command

    command.downgrade(migration, "0014_uninstall")
    with psycopg.connect(dsn) as db:
        host = db.execute(
            "INSERT INTO hosts(config) VALUES('{}') RETURNING id"
        ).fetchone()[0]
        db.execute(
            "INSERT INTO work_directories(host_id,path,identity) VALUES(%s,'/prior','legacy')",
            (host,),
        )
    command.upgrade(migration, "head")
    with psycopg.connect(dsn) as db:
        assert db.execute("SELECT path,auto_edit FROM work_directories").fetchall() == [
            ("/prior", False)
        ]
    command.downgrade(migration, "0014_uninstall")
    with psycopg.connect(dsn) as db:
        assert db.execute("SELECT path FROM work_directories").fetchall() == [
            ("/prior",)
        ]


def test_delete_directory_and_history(project, dsn):
    c, directory, cfg, repo, _, _ = project
    endpoint = f"/api/directories/{directory}"
    assert c.post(endpoint, json=dict(cfg, archived=True)).status_code == 422
    params = {"title": "one", "goal": "test", "criteria": "test", "agent_id": 2}
    task = post(c, "tasks", directory_id=directory, **params)["id"]
    other = post(c, "tasks", **params)["id"]
    with psycopg.connect(dsn) as db:
        db.execute(
            """INSERT INTO native_permits
            (id,owner_id,host_id,agent_id,directory_id,link,expires,engine)
            VALUES(gen_random_uuid(),1,2,2,%s,'offline',now(),'codex')""",
            (directory,),
        )
    assert c.delete(endpoint).status_code == 409
    assert get(c, "tasks/" + task)["id"] == task
    with psycopg.connect(dsn) as db:
        db.execute("DELETE FROM native_permits")
    target = {"directory_id": directory, "agent_id": 2}
    c.post(
        "/api/native/send", json=dict(target, client_id=str(uuid4()), content="retain")
    )
    [original] = post(c, "native/list", **target)["sessions"]
    assert c.delete(endpoint).status_code == 200
    assert c.get("/api/tasks/" + task).status_code == 404
    assert get(c, "tasks/" + other)["id"] == other
    with psycopg.connect(dsn) as db:
        assert not db.execute(
            "SELECT 1 FROM audit_logs WHERE action LIKE 'directories.%' OR action LIKE 'native.%'"
        ).fetchone()
        assert not db.execute("SELECT 1 FROM native_cache").fetchone()
    assert (repo / "README.md").exists()
    assert not get(c, "directories")["directories"]
    assert c.delete(endpoint).status_code == 404
    restored = post(c, "directories", **cfg)["id"]
    assert restored != directory
    [reloaded] = post(c, "native/list", directory_id=restored, agent_id=2)["sessions"]
    assert reloaded["thread"] == original["thread"]
