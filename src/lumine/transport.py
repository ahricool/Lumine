"""Pinned SSH transport shared by inventory and the read-only Codex runtime."""

import asyncio
import json
import shlex
from pathlib import Path
from typing import Protocol

import asyncssh

PROBE = "exec python3 -I -c " + shlex.quote(
    Path(__file__).with_name("probe.py").read_text()
)


class DeliveryUnknown(ValueError):
    """Transport could not establish a terminal remote outcome."""


class HostTransport(Protocol):
    async def probe(self, directories: list[str]) -> dict: ...
    async def chat(self, prompt: str, schema: dict | None): ...


class SSHTransport:
    def connect(self):
        return asyncssh.connect(
            self.host,
            int(self.port),
            username=self.username,
            password=self.password or None,
            known_hosts=([asyncssh.import_public_key(self.host_key)], [], []),
            client_keys=[asyncssh.import_private_key(self.private_key)]
            if self.private_key
            else None,
            agent_path=None,
            config=None,
            connect_timeout=12,
        )

    async def invoke(self, command, payload):
        async with (
            self.connect() as conn,
            conn.create_process(command, stderr=asyncssh.DEVNULL) as proc,
        ):
            proc.stdin.write(json.dumps(payload) + "\n")
            return await proc.wait()

    async def probe(self, directories):
        async with asyncio.timeout(18):
            result = await self.invoke(
                PROBE, {"path": self.path, "directories": directories}
            )
        if result.exit_status or len(result.stdout) > 65536:
            raise ValueError("主机采集失败")
        data = json.loads(result.stdout)
        return {
            k: data[k]
            for k in (
                "os",
                "arch",
                "cores",
                "cpu",
                "memory",
                "memory_used",
                "disk",
                "disk_used",
                "gpu",
                "directories",
                "version",
                "warning",
            )
            if k in data
        }
