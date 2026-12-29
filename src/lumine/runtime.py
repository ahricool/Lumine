"""Runtime lifecycle shared by direct and RSI runs. Cancellation propagates to
the active HTTP request / SSH channel via asyncio task cancellation.
"""

import asyncio
import copy
import os
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Protocol

import httpx

from .codex_ssh import CodexSSH
from .model import Agent, ModelError
from .resources import digest, scrub
from .transport import HostTransport


@dataclass
class Receipt:
    model: str | None = None
    tokens: int | None = None
    cost: float | None = None
    call_id: int | None = None
    cancelled: bool = False
    before_send: Callable[[], Awaitable[None]] | None = None


receipt = ContextVar("receipt", default=None)


class RuntimeAdapter(Protocol):
    capabilities: tuple[str, ...]

    def validate(self): ...
    async def detect(self, directories: list[str]) -> dict: ...
    async def execute(self, method, *args): ...
    async def cancel(self): ...
    async def close(self): ...


class Runtime:
    capabilities = ("direct", "rsi", "text")

    def __init__(self, client):
        self.client = client
        self.active = set()

    def validate(self):
        return self.client.config_error

    async def execute(self, method, *args):
        job = asyncio.create_task(getattr(self.client, method)(*args))
        self.active.add(job)
        try:
            return await job
        finally:
            self.active.discard(job)

    async def cancel(self):
        jobs = list(self.active)
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)

    async def close(self):
        await self.cancel()


class CodexRuntime(Runtime):
    async def detect(self, directories):
        transport: HostTransport = self.client.ssh
        return await transport.probe(directories)


class ChatRuntime(Runtime):
    async def detect(self, directories):
        async with httpx.AsyncClient(timeout=8, trust_env=False) as http:
            response = await http.get(
                self.client.url + "/models",
                headers={"Authorization": "Bearer " + self.client.key},
            )
            if response.status_code in (404, 405):
                return {"version": None, "unsupported": True}
            response.raise_for_status()
            models = [
                m["id"] for m in response.json()["data"] if isinstance(m.get("id"), str)
            ]
            return {
                "version": response.headers.get("openai-version"),
                "models": models[:2000],
            }


def build(base, host, spec):
    client = copy.copy(base)
    ref = host["reference"]
    prefix = "LUMINE_RESOURCE_" + ref + "_"

    def read(name, default=""):
        return os.getenv(prefix + name, default)

    if ref != "ENV":
        if host["transport"] == "worker":
            from .bridge import WorkerChannel

            client = Agent(ssh=WorkerChannel(None, None))
        elif host["runtime"] == "codex":
            ssh = CodexSSH()
            ssh.host = host["address"]
            ssh.port = str(host["port"])
            ssh.username = read("USERNAME")
            ssh.password = read("PASSWORD")
            ssh.private_key = read("PRIVATE_KEY")
            ssh.host_key = read("HOST_KEY")
            ssh.path = read("CODEX_PATH", "~/.local/bin/codex")
            client = Agent(ssh=ssh)
        else:
            client = Agent(
                api=(read("BASE_URL").rstrip("/"), read("MODEL"), read("API_KEY"))
            )
    if hasattr(client, "ssh"):
        client.ssh = copy.copy(client.ssh)
        client.ssh.directory = spec["directory"]
        client.ssh.model = spec["model"]
    if spec["model"]:
        client.name = spec["model"]
    client.persona = "\n".join(filter(None, [spec["role"], spec["prompt"]]))
    return (CodexRuntime if client.provider == "codex" else ChatRuntime)(client)


@dataclass(frozen=True)
class Model:
    provider: str
    name: str
    revision: str

    @classmethod
    def configured(cls, client, spec):
        return cls(
            spec.get("engine", client.provider),
            client.name,
            spec["revision"] or os.getenv("LUMINE_MODEL_REVISION", ""),
        )


def fingerprint(client, spec, task, version, legacy=False):
    values = [
        version,
        client.name,
        client.url if client.provider != "codex" or legacy else "codex",
        os.getenv("LUMINE_MODEL_REVISION", ""),
        os.getenv("DRSI_REPLAY_PARALLELISM_PENALTY", "0.05"),
    ]
    if client.provider == "codex":
        values.append("codex")
    if not legacy:
        values.extend(
            [spec[k] for k in ("revision", "role", "prompt", "directory", "permission")]
        )
        values.append(
            {
                k: task.get(k)
                for k in (
                    "goal",
                    "criteria",
                    "required",
                    "max_chars",
                    "budget",
                    "mode",
                    "workspace_id",
                )
            }
        )
    if spec.get("engine") in ("agy", "claude"):
        values.append(spec["engine"])
    if task.get("mode") == "rsi" and getattr(
        getattr(client, "ssh", None), "worker_channel", False
    ):
        values.extend(["native-rsi-v1", task.get("host_id"), task.get("agent_id")])
    if task.get("directory_id"):
        # Keep the two empty slots in existing standalone directory RSI signatures.
        values.extend(
            [
                None,
                task["directory_id"],
                task.get("directory_identity"),
                task.get("project_write"),
                None,
            ]
        )
    return digest(values)


def report(task, model, usage):
    record = receipt.get()
    if record is not None:
        record.model = scrub(model)
        if isinstance(usage, dict):
            tokens = usage.get("total_tokens")
            cost = usage.get("cost_usd")
            if type(tokens) is int and 0 <= tokens < 2**62:
                record.tokens = tokens
            if type(cost) in (int, float) and 0 <= cost < 1e10:
                record.cost = cost
    if task is not None and model and task.setdefault("actual_model", model) != model:
        raise ModelError("实际模型已切换，请恢复原配置。")
