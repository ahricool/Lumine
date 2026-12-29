"""Two control centers, two outbound Workers, ephemeral PG and a simulated CLI."""

import json
import secrets
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import httpx
import psycopg
import pytest
from lab import lab, port, stop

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


def talk(c, path, content):
    res = post(c, path + "/messages", content=content, client_id=str(uuid4()))
    return res["task_id"]


def chat(c, directory, agent=2):
    session = post(c, "sessions", directory_id=directory, agent_id=agent)
    return "sessions/" + str(session["id"])


@pytest.fixture
def project(dsn, tmp_path, monkeypatch):
    root = tmp_path.resolve()
    monkeypatch.setenv("HOME", str(root))
    repo = root / "repo"
    repo.mkdir()
    for name in ("README.md", "answer.txt", "schema.json"):
        (repo / name).write_text("fixture-" + name)
    cli = Path(__file__).with_name("chat_cli.py").resolve()
    with lab(
        dsn, port(), 2, real_cli=cli, legacy_sessions=True, project_roots=str(root)
    ) as (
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
            "archived": False,
        }
        assert not get(c, "directories")["directories"]
        directory = post(c, "directories", **cfg)["id"]
        yield c, directory, cfg, repo, workers, servers
        for name in ("answer.txt", "schema.json"):
            assert (repo / name).read_text() == "fixture-" + name


def event(stream, path, kind, *, last=0, contains=""):
    with stream.stream(
        "GET",
        "/api/" + path + "/stream?after=0",
        headers={"Last-Event-ID": str(last)},
        timeout=10,
    ) as response:
        response.raise_for_status()
        cursor = None
        for line in response.iter_lines():
            if line.startswith("id:"):
                cursor = int(line[3:])
            if line.startswith("data:"):
                obj = json.loads(line[5:])
                assert obj["session_id"] == int(path.split("/")[-1])
                assert cursor > last
                if obj["kind"] == kind and contains in obj["text"]:
                    return cursor, obj
    pytest.fail("chat stream ended prematurely")


def test_concurrent_submission_stream_reconnect_restart_and_context(project):
    c, directory, _, _, _, servers = project
    path = chat(c, directory)
    marker = "MARK-" + secrets.token_hex(8)
    body = {"client_id": str(uuid4()), "content": f"记住 {marker} LAB_DELAY"}
    with ThreadPoolExecutor(2) as pool:
        a, b = pool.map(lambda _: post(c, path + "/messages", **body), range(2))
    assert a == b
    cursor, delta = event(c, path, "text")
    key = a["task_id"]
    assert get(c, "tasks/" + key)["state"] == "running"
    assert delta["message_id"] == a["message_id"] and delta["seq"] >= 1
    assert (
        c.post(
            "/api/" + path + "/messages", json=dict(body, client_id=str(uuid4()))
        ).status_code
        == 409
    )
    assert done(c, key)["calls"] == 1
    _, tail = event(c, path, "text", last=cursor, contains="fixture-README")
    assert (tail["run_id"], tail["epoch"]) == (delta["run_id"], delta["epoch"])
    history = get(c, path)["messages"]
    assert len(history) == 2
    # The preview may withhold a trailing fragment matching a credential prefix.
    assert history[-1]["content"].startswith(delta["text"] + tail["text"])
    assert history[-1]["content"].endswith("fixture-README.md")
    assert history[-1]["events"]
    # Restart the controller serving this browser and resume with the same cookie.
    stop(servers[0][0])
    c.restart(servers[0][0])

    def ready():
        try:
            return c.get("/api/health").is_success
        except httpx.HTTPError:
            return False

    wait(ready, bool)
    assert get(c, path)["messages"] == history
    done(c, talk(c, path, "刚才的标记是什么？ LAB_MEMORY"))
    assert marker in get(c, path)["messages"][-1]["content"]
    other = chat(c, directory)
    done(c, talk(c, other, "刚才的标记是什么？ LAB_MEMORY"))
    assert marker not in get(c, other)["messages"][-1]["content"]
    done(c, talk(c, path, "LAB_LONG"))
    page = get(c, path + "?limit=2")
    assert page["more"] and page["messages"][-1]["content"].endswith("长回复" * 1000)
    cursor = page["messages"][0]["id"]
    earlier = get(c, path + f"?before={cursor}")["messages"]
    assert len(earlier) == 4 and earlier[-1]["id"] < cursor


def test_new_messages_in_pre_upgrade_session_can_write(project, dsn):
    c, directory, _, repo, _, _ = project
    path = chat(c, directory)
    with psycopg.connect(dsn) as db:
        db.execute(
            "UPDATE chat_sessions SET writable=false WHERE directory_id=%s",
            (directory,),
        )
        db.execute(
            "UPDATE work_directories SET writable=false, shared=false WHERE id=%s",
            (directory,),
        )
    done(c, talk(c, path, "LAB_WRITE"))
    assert (repo / "README.md").read_text() == "fixture-README.md!"


def test_writes_serialized_cancelled_and_unknown_not_replayed(project):
    c, directory, _, repo, workers, _ = project
    assert (
        c.post(
            "/api/sessions",
            json={"directory_id": directory, "agent_id": 2, "writable": False},
        ).status_code
        == 422
    )
    a, b = chat(c, directory, 2), chat(c, directory, 3)
    x, y = talk(c, a, "LAB_WRITE"), talk(c, b, "LAB_WRITE")
    done(c, x)
    done(c, y)
    assert (repo / "README.md").read_text() == "fixture-README.md!!"
    assert any(e["kind"] == "file" for e in get(c, a)["messages"][-1]["events"])
    direct = chat(c, directory)
    key = talk(c, direct, "LAB_SLOW")
    event(c, direct, "text")
    post(c, f"tasks/{key}/cancel")
    done(c, key, "cancelled")
    # Drop the Worker after a real in-flight delta. A second Worker remains online.
    lost = chat(c, directory, 3)
    key = talk(c, lost, "LAB_SLOW")
    event(c, lost, "text")
    workers[0].kill()
    workers[0].wait(timeout=5)
    # A replacement Worker cannot attest to its predecessor’s in-flight write.
    c.restart(workers[0])
    pending = done(c, key, "waiting")
    assert pending["unresolved"]
    assert c.post(f"/api/tasks/{key}/retry", json={}).status_code == 409
    runs = get(c, f"tasks/{key}/runs")
    assert [(r["host_id"], r["agent_id"], r["calls"]) for r in runs] == [(2, 3, 1)]
    assert get(c, lost)["session"]["host_id"] == 2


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
    assert c.post(
        "/api/sessions", json={"directory_id": directory, "agent_id": 4}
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
        params = {"directory_id": directory, "agent_id": 2}
        assert guest.post("/api/sessions", json=params).status_code in (403, 404)
        post(c, f"users/{uid}/access", resource="hosts", key=2, allowed=True)
        path = chat(guest, directory)
        assert c.get("/api/" + path).status_code in (403, 404)
        with psycopg.connect(dsn) as db:
            db.execute(
                """UPDATE hosts SET config=config||'{"maintenance":true}' WHERE id=2"""
            )
        key = talk(guest, path, "LAB_READ")
        assert get(guest, f"tasks/{key}")["state"] == "queued"
        post(c, f"users/{uid}/access", resource="hosts", key=2, allowed=False)
        assert guest.post("/api/sessions", json=params).status_code in (403, 404)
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


def test_frozen_rsi_keeps_a_single_card_and_returns_answer(project):
    c, directory, _, _, _, _ = project
    path = chat(c, directory)
    done(c, talk(c, path, "LAB_READ"))
    selected = get(c, path)["messages"][-1]["id"]
    payload = {
        "client_id": str(uuid4()),
        "message_ids": [selected],
        "goal": "说明项目说明文件",
        "criteria": "列出真实标记",
        "budget": 3,
        "rounds": 1,
    }
    rsi = post(c, path + "/rsi", **payload)
    assert post(c, path + "/rsi", **payload) == rsi
    key = rsi["task_id"]
    post(c, f"tasks/{key}/pause")
    before = done(c, key, "paused")
    marker = secrets.token_hex(12)
    done(c, talk(c, path, "LAB_READ " + marker))
    post(c, f"tasks/{key}/resume")
    result = done(c, key)
    assert marker not in json.dumps(result)
    assert before["goal"] == result["goal"]
    [card] = [m for m in get(c, path)["messages"] if m["role"] == "rsi"]
    assert card["rsi"]["best"] == 85 and card["rsi"]["completed"] == 1
    assert card["task_id"] == key and "fixture-README" in card["content"]


def test_invalidated_path_retry_legacy_worker_and_archive(project, dsn):
    c, directory, cfg, repo, workers, _ = project
    path = chat(c, directory)
    sibling = chat(c, directory, agent=3)
    post(c, path, pinned=True, title="Pinned")
    first = get(c, "sessions?limit=1")
    assert first["more"] and first["sessions"][0]["title"] == "Pinned"
    second = get(c, "sessions?limit=1&offset=1")
    assert second["sessions"][0]["id"] == int(sibling.split("/")[-1])
    assert len(get(c, "sessions?q=pinned")["sessions"]) == 1
    post(c, sibling, archived=True)
    assert len(get(c, "sessions?archived=true")["sessions"]) == 1

    # A missing path fails. Recreating it must not require an admin to unblock it.
    moved = repo.rename(repo.with_name("actual"))
    try:
        task = talk(c, path, "LAB_READ")
        done(c, task, "failed")
        reply = get(c, path)["messages"][-1]
        assert "目录" in reply["reason"]
        check = c.post(f"/api/directories/{directory}/validate", json={})
        assert check.status_code == 409 and "目录" in check.text
        repo.mkdir()
        (repo / "README.md").write_text("replacement")
        post(c, f"tasks/{task}/retry")
        done(c, task)
    finally:
        if repo.exists():
            repo.rename(repo.with_name("replacement"))
        moved.rename(repo)
    assert not post(c, f"directories/{directory}/validate")["reason"]
    history = get(c, path)["messages"]
    assert len(history) == 2 and history[-1]["id"] == reply["id"]
    assert "replacement" in history[-1]["content"]
    assert c.post(f"/api/tasks/{task}/run", json={}).status_code == 409

    # Simulate the health frame produced by protocol 2.0 (no projects capability).
    # Synchronize with the heartbeat before replacing this single sample.
    post(c, "hosts/2/probe")
    with psycopg.connect(dsn) as db:
        db.execute("UPDATE hosts SET health=health-'projects' WHERE id=2")
    payload = {"client_id": str(uuid4()), "content": "No fallback"}
    refused = c.post("/api/" + path + "/messages", json=payload)
    assert refused.status_code == 409 and "升级" in refused.text
    stop(workers[0])
    wait(lambda: get(c, path)["session"], lambda session: "离线" in session["reason"])
    assert c.post("/api/" + path + "/messages", json=payload).status_code == 409
    assert get(c, path)["messages"] == history
    post(c, f"directories/{directory}", **dict(cfg, archived=True))
    assert not get(c, "directories")["directories"]
    assert get(c, path)["messages"] == history and (repo / "README.md").exists()


def test_writer_waits_for_manual_review_even_after_process_exit(project, dsn):
    c, directory, _, repo, _, _ = project
    a, b = chat(c, directory, 2), chat(c, directory, 3)
    key = talk(c, a, "LAB_LOST")
    pending = done(c, key, "waiting")
    assert pending["unresolved"]
    assert (repo / "README.md").read_text() == "fixture-README.md!"
    # External process termination alone does not verify which changes were applied.
    with psycopg.connect(dsn) as db:
        db.execute(
            "UPDATE usage_records SET stopped=true WHERE run_id=%s",
            (pending["run_id"],),
        )
    queued = talk(c, b, "LAB_WRITE")
    waiting = wait(
        lambda: get(c, f"tasks/{queued}"),
        lambda t: "待核对" in t["stage"] or t["state"] != "queued",
    )
    assert waiting["state"] == "queued" and waiting["calls"] == 0
    post(
        c,
        f"tasks/{key}/abandon",
        expected=pending["run_id"],
        call_ids=pending["unresolved"],
    )
    done(c, queued)
    assert get(c, a)["messages"][-1]["abandoned"]
    assert (repo / "README.md").read_text() == "fixture-README.md!!"


def test_project_is_independent_of_text_scratch_root_and_freezes_user_input(
    project, dsn
):
    c, directory, _, _, _, _ = project
    path = chat(c, directory)
    with psycopg.connect(dsn) as db:
        db.execute(
            """UPDATE agents SET config=jsonb_set(config,'{directory}',to_jsonb('/missing-text-root'::text))
            WHERE id=2"""
        )
    key = talk(c, path, "LAB_DELAY")
    event(c, path, "text")
    question, partial = get(c, path)["messages"]
    body = {
        "goal": "拟定方案",
        "criteria": "列出依据",
        "budget": 3,
        "client_id": str(uuid4()),
    }
    refused = c.post(
        "/api/" + path + "/rsi", json=dict(body, message_ids=[partial["id"]])
    )
    assert refused.status_code == 409
    linked = post(c, path + "/rsi", **body, message_ids=[question["id"]])
    assert done(c, key)["actual_host_id"] == 2
    result = done(c, linked["task_id"])
    assert result["actual_agent_id"] == 2
    assert result["context"] == [
        {"id": question["id"], "role": "user", "content": "LAB_DELAY"}
    ]
    assert [t["id"] for t in get(c, "tasks?mode=rsi&linked=true")["tasks"]] == [
        linked["task_id"]
    ]


def test_confirmed_retry_keeps_previous_file_record(project):
    c, directory, _, repo, _, _ = project
    path = chat(c, directory)
    key = talk(c, path, "LAB_LOST")
    pending = done(c, key, "waiting")
    old = get(c, path)["messages"][-1]
    assert any(e["kind"] == "file" for e in old["events"])
    post(
        c,
        f"tasks/{key}/confirm",
        expected=pending["run_id"],
        call_ids=pending["unresolved"],
    )
    retry = done(c, key, "waiting")
    assert pending["run_id"] != retry["run_id"]
    assert (repo / "README.md").read_text().endswith("!!")
    reply = get(c, path)["messages"][-1]
    assert reply["id"] == old["id"]
    writes = [e for e in reply["events"] if e["kind"] == "file"]
    assert len(writes) == 2
    assert [e["run_id"] for e in writes] == [pending["run_id"], retry["run_id"]]
    assert reply["content"] == old["content"]


def test_paused_direct_can_resume_before_next_question(project):
    c, directory, _, _, _, _ = project
    path = chat(c, directory)
    task = talk(c, path, "LAB_DELAY")
    post(c, f"tasks/{task}/pause")
    done(c, task, "paused")
    other = {"client_id": str(uuid4()), "content": "LAB_READ"}
    blocked = c.post(f"/api/{path}/messages", json=other)
    assert blocked.status_code == 409 and "暂停" in blocked.text
    assert len(get(c, path)["messages"]) == 2
    post(c, f"tasks/{task}/resume")
    done(c, task)
    done(c, post(c, path + "/messages", **other)["task_id"])
    assert len(get(c, path)["messages"]) == 4


def test_discovered_cli_sessions_and_default_writes(dsn, tmp_path):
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
        legacy_sessions=True,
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
            path = chat(c, directory, ids[engine])
            assert get(c, path)["session"]["engine"] == engine
            key = talk(c, path, "LAB_WRITE")
            task = done(c, key)
            assert task["actual_model"] == engine + "-test"
            run = get(c, f"tasks/{key}/runs")[0]
            assert run["usage"][0]["runtime"] == engine
            assert run["snapshot"]["model_config"]["provider"] == engine
            assert run["snapshot"]["version"] == "2.1.337"
            assert (repo / "result.txt").read_text() == "sandbox transcript"
            (repo / "result.txt").unlink()
            messages = get(c, path)["messages"]
            assert [e["kind"] for e in messages[-1]["events"]] == ["tool", "file"]
            done(c, talk(c, path, "LAB_ESCAPE"))
            assert get(c, path)["messages"][-1]["content"] == "denied"
            params = {
                "client_id": str(uuid4()),
                "message_ids": [messages[-1]["id"]],
                "goal": "summarize",
                "criteria": "ok",
                "budget": 3,
                "rounds": 1,
            }
            key = post(c, path + "/rsi", **params)["task_id"]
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
        response = c.post(
            "/api/" + path + "/messages",
            json={"content": "no fallback", "client_id": str(uuid4())},
        )
        assert response.status_code == 409
        assert get(c, path)["messages"]


def test_sole_cli_removed_and_reinstalled(dsn, tmp_path):
    repo = tmp_path.resolve()
    cli = repo / "fixture"
    shutil.copy(Path(__file__).with_name("stream_cli.py"), cli)
    (repo / "README.md").write_text("fixture")
    with lab(
        dsn,
        port(),
        real_cli=repo / "missing",
        legacy_sessions=True,
        project_roots=str(repo),
        cli_paths={"agy": str(cli)},
    ) as (c, _, _):
        agent = next(a for a in get(c, "overview")["agents"] if a["host_id"] == 2)
        assert agent["engine"] == "agy" and agent["available"]
        cfg = {"host_id": 2, "agent_ids": [agent["id"]], "path": str(repo)}
        d = post(c, "directories", **cfg)["id"]
        path = chat(c, d, agent["id"])
        cli.rename(repo / "removed")
        assert not post(c, "hosts/2/probe")["engines"]
        assert get(c, path)["session"]["reason"]
        assert (
            c.post(
                "/api/" + path + "/messages",
                json={"client_id": str(uuid4()), "content": "no fallback"},
            ).status_code
            == 409
        )
        (repo / "removed").rename(cli)
        assert post(c, "hosts/2/probe")["engines"] == {"agy": "2.1.337"}
        assert not get(c, path)["session"]["reason"]
        key = talk(c, path, "LAB_WRITE LAB_LOST")
        assert done(c, key, "waiting")["unresolved"]
        assert (repo / "result.txt").read_text() == "fixture"
        assert c.post(f"/api/tasks/{key}/retry", json={}).status_code == 409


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
