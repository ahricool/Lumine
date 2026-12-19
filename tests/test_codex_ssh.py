"""Run the actual SSH client against a loopback test server with a fake CLI."""

import asyncio
import json
import os
import shlex
import subprocess
import sys

import asyncssh
import pytest

from lumine.codex_ssh import COMMAND
from lumine.model import Agent, ModelError, Review
from lumine.runner import Runner
from lumine.store import Store


class Server(asyncssh.SSHServer):
    def begin_auth(self, username):
        return True

    def password_auth_supported(self):
        return True

    def validate_password(self, username, password):
        return username == "user" and password == "test-password"


async def run_command(channel):
    assert channel.command == COMMAND
    assert "secret prompt" not in channel.command
    assert "test-password" not in channel.command
    proc = await asyncio.create_subprocess_exec(
        *shlex.split(COMMAND)[1:],
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    proc.stdin.write((await channel.stdin.readline()).encode())
    await proc.stdin.drain()
    disconnected = asyncio.create_task(channel.stdin.read())
    finished = asyncio.create_task(proc.wait())
    await asyncio.wait([disconnected, finished], return_when=asyncio.FIRST_COMPLETED)
    proc.stdin.close()
    disconnected.cancel()
    await asyncio.gather(disconnected, return_exceptions=True)
    status = await finished
    if not channel.is_closing():
        channel.stdout.write((await proc.stdout.read()).decode())
        channel.exit(status)


def test_ssh_auth_schema_and_pause(tmp_path, monkeypatch, dsn):
    pid = tmp_path / "pid"
    cli = tmp_path / "codex with spaces"
    cli.write_text(f"""#!{sys.executable}
import json, os, sys, time
from pathlib import Path
assert "read-only" in sys.argv and "--ephemeral" in sys.argv
assert "shell_tool" in sys.argv and "--ignore-user-config" in sys.argv
assert "secret prompt" not in str(sys.argv)
text = sys.stdin.read()
assert "secret prompt" in text
if "sleep" in text:
    Path({str(pid)!r}).write_text(str(os.getpid()))
    time.sleep(20)
if "fail" in text:
    sys.exit("sensitive")
assert json.loads(Path("schema.json").read_text())["additionalProperties"] is False
Path("answer.txt").write_text("ok")
""")
    cli.chmod(0o700)

    async def check():
        key = asyncssh.generate_private_key("ssh-ed25519")
        async with await asyncssh.listen(
            "127.0.0.1",
            0,
            server_factory=Server,
            server_host_keys=[key],
            process_factory=run_command,
        ) as listener:
            monkeypatch.setenv("LUMINE_PROVIDER", "codex")
            monkeypatch.setenv("LLM_CLI_SSH_HOST", "127.0.0.1")
            monkeypatch.setenv("LLM_CLI_SSH_PORT", str(listener.get_port()))
            monkeypatch.setenv("LLM_CLI_SSH_USERNAME", "user")
            monkeypatch.setenv("LLM_CLI_SSH_PASSWORD", "wrong")
            monkeypatch.setenv("LLM_CLI_CODEX_PATH", str(cli))
            monkeypatch.setenv(
                "LUMINE_SSH_HOST_KEY", key.export_public_key().decode().strip()
            )
            with pytest.raises(ModelError, match="登录失败"):
                await Agent().chat("sys", "secret prompt")
            monkeypatch.setenv("LLM_CLI_SSH_PASSWORD", "test-password")
            agent = Agent()
            runner = Runner(Store(dsn), agent)
            task = runner.create({"title": "ssh"})
            assert "test-password" not in agent.url
            assert "test-password" not in json.dumps(task)
            monkeypatch.setenv("LLM_CLI_SSH_PASSWORD", "changed")
            assert Runner(runner.store, Agent()).compatible(task)
            monkeypatch.setenv("LLM_CLI_SSH_PASSWORD", "test-password")
            assert await agent.chat("sys", "secret prompt\n$HOME", Review) == "ok"
            with pytest.raises(ModelError, match="执行失败") as exc:
                await agent.chat("sys", "secret prompt fail")
            assert "sensitive" not in str(exc.value)
            monkeypatch.setenv(
                "LUMINE_SSH_HOST_KEY",
                asyncssh.generate_private_key("ssh-ed25519")
                .export_public_key()
                .decode(),
            )
            assert not Runner(runner.store, Agent()).compatible(task)
            with pytest.raises(ModelError, match="公钥不匹配"):
                await Agent().chat("sys", "secret prompt")
            job = asyncio.create_task(agent.chat("sys", "secret prompt sleep"))
            async with asyncio.timeout(5):
                while not pid.exists():
                    await asyncio.sleep(0.05)
                job.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await job
                with pytest.raises(ProcessLookupError):
                    while True:
                        os.kill(int(pid.read_text()), 0)
                        await asyncio.sleep(0.05)

    asyncio.run(check())


def test_remote_timeout_stops_cli(tmp_path):
    pid = tmp_path / "child"
    cli = tmp_path / "slow-codex"
    cli.write_text(f"#!/bin/sh\necho $$ > {pid!s}\nexec sleep 30\n")
    cli.chmod(0o700)
    payload = {"model": "test", "prompt": "test", "schema": None, "path": str(cli)}
    with subprocess.Popen(
        [
            sys.executable,
            "-c",
            # Allow the child to start and record its PID even on a busy test host.
            "from lumine.codex_host import main; raise SystemExit(main(2))",
        ],
        env={**os.environ, "PYTHONPATH": "src"},
        stdin=subprocess.PIPE,
        text=True,
    ) as proc:
        proc.stdin.write(json.dumps(payload) + "\n")
        proc.stdin.flush()
        assert proc.wait(timeout=8) == 124
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid.read_text()), 0)
