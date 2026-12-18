import asyncio
import json
import os
import sys

import httpx
import pytest

from lumine import codex_host
from lumine.api import create_app
from lumine.model import Agent, ModelError, Review, Truncated
from lumine.runner import Runner
from lumine.store import Store


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in list(os.environ):
        if name.startswith("LUMINE_"):
            monkeypatch.delenv(name)


def test_missing_key_blocks_new_work_but_preserves_history(tmp_path):
    async def check():
        path = tmp_path / "agent.db"
        old = Runner(Store(path), Agent()).create({"title": "original"})
        app = create_app(path)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test",
                headers={"X-Lumine": "agent"},
            ) as client,
        ):
            url = "/api/tasks/" + old["id"]
            listing = (await client.get("/api/tasks")).json()
            assert "LUMINE_API_KEY" in listing["config_error"]
            assert (await client.get(url)).json()["title"] == "original"
            assert (await client.post(url + "/run", json={})).status_code == 503
            params = {"title": "a", "goal": "b", "criteria": "c"}
            response = await client.post("/api/tasks", json=params)
            assert response.status_code == 503
            assert list(Store(path).load().values()) == [old]

    asyncio.run(check())


def test_api_transport_and_errors(monkeypatch):
    monkeypatch.setenv("LUMINE_API_KEY", "private-key")
    monkeypatch.setenv("LUMINE_BASE_URL", "https://example.invalid/v1/")
    monkeypatch.setenv("LUMINE_MODEL", "custom")
    agent = Agent()

    async def post(client, url, json, headers):
        assert url == "https://example.invalid/v1/chat/completions"
        assert json["model"] == "custom"
        assert headers == {"Authorization": "Bearer private-key"}
        assert "private-key" not in str(json)
        request = httpx.Request("POST", url)
        if "response_format" in json:
            schema = json["response_format"]["json_schema"]
            assert schema["strict"] and schema["name"] == "Review"
            assert schema["schema"]["additionalProperties"] is False
            msg = {"content": '{"score":97,"feedback":"ok"}'}
            return httpx.Response(
                200, request=request, json={"choices": [{"message": msg}]}
            )
        if json["messages"][1]["content"] == "cut":
            choice = {"finish_reason": "length", "message": {"content": "partial"}}
            return httpx.Response(200, request=request, json={"choices": [choice]})
        return httpx.Response(401, request=request, text="private-key")

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    assert asyncio.run(agent.chat("system", "prompt", Review))
    with pytest.raises(Truncated, match="partial"):
        asyncio.run(agent.chat("system", "cut"))
    with pytest.raises(ModelError, match="401") as exc:
        asyncio.run(agent.chat("system", "error"))
    assert "private-key" not in str(exc.value)


def test_codex_transport_isolated_from_api(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMINE_PROVIDER", "codex")
    monkeypatch.setenv("LUMINE_API_KEY", "never-forward")
    monkeypatch.setenv("LUMINE_CODEX_URL", "http://host.docker.internal:8311")
    agent = Agent()

    async def post(client, url, json):
        assert url == "http://host.docker.internal:8311/generate"
        assert "authorization" not in client.headers
        assert "never-forward" not in str(json)
        assert json["schema_name"] == "Review"
        assert json["model"] == agent.name
        assert json["revision"] == ""
        return httpx.Response(409, request=httpx.Request("POST", url), text="sensitive")

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    with pytest.raises(ModelError, match="LUMINE_MODEL_REVISION") as exc:
        asyncio.run(agent.chat("system", "prompt", Review))
    assert "sensitive" not in str(exc.value)
    store = Store(tmp_path / "db")
    task = Runner(store, agent).create({})
    monkeypatch.setenv("LUMINE_PROVIDER", "api")
    monkeypatch.setenv("LUMINE_MODEL", agent.name)
    monkeypatch.setenv("LUMINE_BASE_URL", agent.url)
    assert not Runner(store, Agent()).compatible(task)
    assert "never-forward" not in json.dumps(task)


@pytest.fixture
def cli(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMINE_PROVIDER", "codex")
    monkeypatch.setenv("LUMINE_CODEX_MODEL", "model")
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("UNRELATED_SECRET", "test")
    script = tmp_path / "codex"
    script.write_text(f"""#!{sys.executable}
import sys, os, json, time
from pathlib import Path
args = sys.argv
assert 'read-only' in args and '--ephemeral' in args
assert '--ignore-user-config' in args and 'shell_tool' in args
assert 'UNRELATED_SECRET' not in os.environ
assert not any('secret prompt' in arg for arg in args)
text = sys.stdin.read()
assert 'secret prompt' in text
assert Path('schema.json').is_file()
assert json.loads(Path('schema.json').read_text())['additionalProperties'] is False
Path({str(tmp_path / "pid")!r}).write_text(str(os.getpid()))
if 'sleep' in text:
    time.sleep(30)
Path('answer.txt').write_text('successful')
if 'fail' in text:
    sys.exit('sensitive')
""")
    script.chmod(0o700)
    return tmp_path / "pid"


def test_host_accepts_backend_json_without_credentials(cli):
    async def check():
        app = codex_host.app
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as c,
        ):
            body = {
                "system": "judge",
                "prompt": "secret prompt",
                "model": "model",
                "revision": "",
                "schema_name": "Review",
            }
            browser = {"Origin": "https://example.invalid"}
            assert (
                await c.post("/generate", json=body, headers=browser)
            ).status_code == 403
            assert (await c.post("/generate", content="bad")).status_code == 415
            c.headers["Content-Type"] = "application/json"
            assert (await c.post("/generate", content="bad")).status_code == 422
            assert (
                await c.post("/generate", json=dict(body, model="other"))
            ).status_code == 409
            assert (
                await c.post("/generate", json=dict(body, revision="changed"))
            ).status_code == 409
            assert (
                await c.post("/generate", json=dict(body, command="exec"))
            ).status_code == 422
            assert (await c.post("/generate", content=b"x" * 524289)).status_code == 413
            assert not cli.exists()
            assert (await c.post("/generate", json=body)).json() == {
                "text": "successful"
            }
            body["prompt"] += " fail"
            response = await c.post("/generate", json=body)
            assert response.status_code == 502
            assert (
                "sensitive" not in response.text and "successful" not in response.text
            )

    asyncio.run(check())


@pytest.mark.parametrize("disconnect", [True, False])
def test_host_stops_child_on_disconnect_or_timeout(cli, monkeypatch, disconnect):
    class Client:
        async def is_disconnected(self):
            return cli.exists() and disconnect

    monkeypatch.setattr(codex_host, "TIMEOUT", 2 if disconnect else 1)
    data = codex_host.Generation(
        system="test",
        prompt="secret prompt sleep",
        model="model",
        revision="",
        schema_name="Policy",
    )
    with pytest.raises(codex_host.HTTPException if disconnect else TimeoutError):
        asyncio.run(codex_host.run_codex(data, Client()))
    with pytest.raises(ProcessLookupError):
        os.kill(int(cli.read_text()), 0)


def test_codex_only_needs_provider(monkeypatch):
    monkeypatch.setenv("LUMINE_PROVIDER", "codex")
    assert Agent().config_error is None


def test_no_automatic_fallback(monkeypatch):
    monkeypatch.setenv("LUMINE_PROVIDER", "unknown")
    monkeypatch.setenv("LUMINE_API_KEY", "valid-api-key")
    assert Agent().config_error
