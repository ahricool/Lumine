"""Shared CLI transport and turn cancellation."""

import asyncio
import json
import os
from contextlib import suppress

if __package__:
    from .project_tools import Project, ProjectError, spawn_group
else:
    from project_tools import Project, ProjectError, spawn_group


class Unconfirmed(Exception):
    """Do not replay an interrupted turn after dispatch."""


class Stopped(Exception):
    """An explicit stop was observed and the process tree was reaped."""


def clean_environment():
    return {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(
            ("LUMINE_", "LLM_CLI_", "POSTGRES_", "PGPASSWORD", "SECRET_KEY")
        )
    }


async def spawn(args, work):
    return await spawn_group(
        *args,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        cwd=work,
        env=dict(clean_environment(), PWD=str(work)),
        limit=4 * 1024 * 1024,
    )


class Transport:
    def __init__(self, request, emit):
        self.request = request
        self.emit = emit
        self.project = Project(request["project"]) if request.get("project") else None
        self.sent = False

    async def send(self, **packet):
        self.proc.stdin.write((json.dumps(packet, ensure_ascii=False) + "\n").encode())
        await self.proc.stdin.drain()

    async def receive(self):
        raw = await self.proc.stdout.readline()
        if not raw:
            raise OSError
        return json.loads(raw)

    async def request_rpc(self, key, method, params):
        await self.send(id=key, method=method, params=params)
        while True:
            packet = await self.receive()
            if "method" in packet:
                if "id" in packet:
                    raise ValueError
                continue
            if packet.get("id") == key:
                if "error" in packet:
                    if method == "thread/resume":
                        # -32600 also covers unrelated invalid requests. Keep CLI details local.
                        error = packet["error"]
                        if (
                            isinstance(error, dict)
                            and error.get("code") == -32600
                            and error.get("message")
                            == f"thread {params['threadId']} already has an active writer"
                        ):
                            raise ProjectError(
                                "该会话正被其他 Codex 客户端占用。请在原客户端关闭该会话后重试。"
                            )
                        raise ProjectError(
                            "Codex 未能恢复该会话，请刷新会话列表后重试。"
                        )
                    raise ProjectError(
                        "Codex 拒绝项目请求，请检查 CLI 版本、模型和登录状态"
                    )
                return packet["result"]


async def run_turn(turn, stop):
    request = turn.request
    job, cancel = asyncio.create_task(turn.run()), asyncio.create_task(stop.wait())
    try:
        async with asyncio.timeout(request["timeout"]):
            done, _ = await asyncio.wait(
                (job, cancel), return_when=asyncio.FIRST_COMPLETED
            )
            if job in done:
                return job.result()
            job.cancel()
            with suppress(asyncio.CancelledError):
                await job
            raise Stopped
    except (ProjectError, Stopped, Unconfirmed):
        raise
    except Exception as exc:
        if turn.sent:
            raise Unconfirmed from exc
        raise ProjectError("执行启动失败，请检查 Worker 的 CLI 版本及登录状态") from exc
    finally:
        for task in (job, cancel):
            task.cancel()
        await asyncio.gather(job, cancel, return_exceptions=True)
