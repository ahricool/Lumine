import asyncio
import os

import httpx
import pytest

from lumine.api import create_app
from lumine.model import Agent, ModelError, Review, Truncated
from lumine.runner import Runner
from lumine.store import Store


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in list(os.environ):
        if name.startswith(("LUMINE_", "LLM_CLI_")):
            monkeypatch.delenv(name)


def test_missing_key_blocks_new_work_but_preserves_history(dsn, sign_in):
    async def check():
        old = Runner(Store(dsn), Agent()).create({"title": "original"}, uid=1)
        app = create_app(dsn)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test",
                headers={"X-Lumine": "agent"},
            ) as client,
        ):
            await sign_in(client)
            url = "/api/tasks/" + old["id"]
            listing = (await client.get("/api/tasks")).json()
            assert "LUMINE_API_KEY" in listing["config_error"]
            assert (await client.get(url)).json()["title"] == "original"
            assert (await client.post(url + "/run", json={})).status_code == 503
            params = {"title": "a", "goal": "b", "criteria": "c"}
            response = await client.post("/api/tasks", json=params)
            assert response.status_code == 503
            assert list(Store(dsn).load().values()) == [old]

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


def test_codex_requires_ssh_and_rejects_bad_settings(monkeypatch):
    monkeypatch.setenv("LUMINE_PROVIDER", "codex")
    monkeypatch.setenv("LUMINE_API_KEY", "unrelated")
    assert "SSH_USERNAME" in Agent().config_error
    monkeypatch.setenv("LLM_CLI_SSH_USERNAME", "user")
    monkeypatch.setenv("LLM_CLI_SSH_PASSWORD", "secret")
    assert "公钥" in Agent().config_error
    monkeypatch.setenv("LLM_CLI_SSH_PORT", "0")
    assert "端口" in Agent().config_error


def test_no_automatic_fallback(monkeypatch):
    monkeypatch.setenv("LUMINE_PROVIDER", "unknown")
    monkeypatch.setenv("LUMINE_API_KEY", "valid-api-key")
    assert Agent().config_error


def test_mounted_credentials_are_literal(tmp_path, monkeypatch):
    import asyncssh

    key = asyncssh.generate_private_key("ssh-ed25519").export_public_key().decode()
    env = tmp_path / ".env"
    env.write_text(
        "LUMINE_PROVIDER=codex\nLLM_CLI_SSH_USERNAME=example\n"
        "LLM_CLI_SSH_PASSWORD='test ${HOME} #$'\n"
        f"LUMINE_SSH_HOST_KEY={key}"
    )
    monkeypatch.setenv("LUMINE_ENV_FILE", str(env))
    monkeypatch.setattr(os, "environ", os.environ.copy())
    agent = Agent()
    assert not agent.config_error
    assert agent.ssh.password == "test ${HOME} #$"
    assert agent.ssh.port == "22" and agent.ssh.host == "host.docker.internal"


@pytest.mark.parametrize(
    ("config", "limit"), [("", 1), ("LUMINE_CODEX_CONCURRENCY=2", 2)]
)
def test_codex_concurrency_from_env(tmp_path, monkeypatch, config, limit):
    from unittest.mock import AsyncMock, MagicMock

    import asyncssh

    key = asyncssh.generate_private_key("ssh-ed25519").export_public_key().decode()
    env = tmp_path / ".env"
    env.write_text(
        "LUMINE_PROVIDER=codex\nLLM_CLI_SSH_USERNAME=user\nLLM_CLI_SSH_PASSWORD=test\n"
        f"LUMINE_SSH_HOST_KEY={key.strip()}\n{config}\n"
    )
    monkeypatch.setattr(os, "environ", os.environ.copy())
    monkeypatch.setenv("LUMINE_ENV_FILE", str(env))
    agent = Agent()
    assert not agent.config_error

    async def check():
        release = asyncio.Event()

        async def wait_for_process():
            await release.wait()
            raise OSError("connection failed")

        connect = MagicMock()
        connection = MagicMock()
        process = MagicMock(wait=AsyncMock(side_effect=wait_for_process))
        connect.return_value.__aenter__.return_value = connection
        connection.create_process.return_value.__aenter__.return_value = process
        monkeypatch.setattr(asyncssh, "connect", connect)
        async with asyncio.timeout(3):
            jobs = [asyncio.create_task(agent.chat("sys", str(i))) for i in range(4)]
            await asyncio.sleep(0)
            assert connect.call_count == process.wait.await_count == limit
            jobs[-1].cancel()  # Waiting for a slot
            jobs[0].cancel()  # Holding a slot
            release.set()
            results = await asyncio.gather(*jobs, return_exceptions=True)
            assert connect.call_count == process.wait.await_count == 3
            assert isinstance(results[0], asyncio.CancelledError)
            assert isinstance(results[-1], asyncio.CancelledError)
            assert all(isinstance(exc, ModelError) for exc in results[1:-1])

    asyncio.run(check())


@pytest.mark.parametrize("value", ["0", "-1", "1.5", "bad"])
def test_invalid_codex_concurrency_only_affects_codex(monkeypatch, value):
    monkeypatch.setenv("LUMINE_CODEX_CONCURRENCY", value)
    monkeypatch.setenv("LUMINE_API_KEY", "test")
    assert Agent().config_error is None
    monkeypatch.setenv("LUMINE_PROVIDER", "codex")
    assert "LUMINE_CODEX_CONCURRENCY" in Agent().config_error
