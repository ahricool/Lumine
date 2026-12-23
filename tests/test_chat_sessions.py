"""Two control centers, two outbound Workers, ephemeral PG and a simulated CLI."""

import json
import secrets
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


def chat(c, directory, agent=2, write=False):
    session = post(
        c, "sessions", directory_id=directory, agent_id=agent, writable=write
    )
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
            "writable": True,
            "users": [],
            "shared": False,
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


def test_writes_serialized_cancelled_and_unknown_not_replayed(project):
    c, directory, _, repo, workers, _ = project
    read = chat(c, directory)
    done(c, talk(c, read, "LAB_WRITE"))
    assert (repo / "README.md").read_text() == "fixture-README.md"
    a, b = chat(c, directory, 2, True), chat(c, directory, 3, True)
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
    lost = chat(c, directory, 3, True)
    key = talk(c, lost, "LAB_SLOW")
    event(c, lost, "text")
    workers[0].kill()
    workers[0].wait(timeout=5)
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
    for target in (repo / ".." / "..", repo / "missing", repo.parent.parent):
        refused = c.post("/api/directories", json=dict(cfg, path=str(target)))
        assert refused.status_code in (403, 409, 422) or refused.json()["reason"]
    with psycopg.connect(dsn) as db:
        password = secrets.token_hex(16)
        uid = db.execute(
            "UPDATE users SET password_hash=%s, quota=0 WHERE role='user' RETURNING id",
            (hash_password(password),),
        ).fetchone()[0]
    for resource in ["hosts", "agents"]:
        post(c, f"users/{uid}/access", resource=resource, key=2, allowed=True)
    with httpx.Client(
        base_url=c.base_url, headers={"X-Lumine": "agent"}, trust_env=False
    ) as guest:
        post(guest, "v1/auth/login", email="guest@localhost.org", password=password)
        assert get(guest, "directories")["directories"] == []
        params = {"directory_id": directory, "agent_id": 2}
        assert guest.post("/api/sessions", json=params).status_code in (403, 404)
        post(c, f"directories/{directory}", **dict(cfg, users=[uid]))
        path = chat(guest, directory)
        assert c.get("/api/" + path).status_code in (403, 404)
        key = talk(guest, path, "LAB_READ")
        assert get(guest, f"tasks/{key}")["state"] == "queued"
        post(c, f"directories/{directory}", **cfg)
        assert guest.post("/api/sessions", json=params).status_code in (403, 404)
        post(c, f"users/{uid}", role="user", enabled=True, quota=2)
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
    path = chat(c, directory, write=True)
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

    # Replacing the path with a different directory must fail even without rechecking.
    moved = repo.rename(repo.with_name("actual"))
    try:
        repo.mkdir()
        (repo / "README.md").write_text("replacement")
        task = talk(c, path, "LAB_READ")
        done(c, task, "failed")
        reply = get(c, path)["messages"][-1]
        assert "replacement" not in reply["content"]
        assert "目录" in reply["reason"]
        assert post(c, f"directories/{directory}/validate")["reason"]
    finally:
        repo.rename(repo.with_name("replacement"))
        moved.rename(repo)
    assert not post(c, f"directories/{directory}/validate")["reason"]
    post(c, f"tasks/{task}/retry")
    done(c, task)
    history = get(c, path)["messages"]
    assert len(history) == 2 and history[-1]["id"] == reply["id"]
    assert "fixture-README" in history[-1]["content"]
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
    a, b = chat(c, directory, 2, True), chat(c, directory, 3, True)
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
    path = chat(c, directory, write=True)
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
