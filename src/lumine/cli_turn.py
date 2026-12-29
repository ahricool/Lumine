"""Isolated stream-json calls for text-only jobs."""

import asyncio
import json
import os
import re
import shutil
import tempfile
from pathlib import Path

if __package__:
    from .project_codex import Transport, run_turn, spawn
    from .project_tools import ProjectError, terminate
else:
    from project_codex import Transport, run_turn, spawn
    from project_tools import ProjectError, terminate


def binary(engine, codex):
    if engine == "codex" and codex is not None:
        return codex
    configured = os.environ.get("LLM_CLI_" + engine.upper() + "_PATH")
    if configured is not None:
        return os.path.expanduser(configured)
    return shutil.which(engine) or str(Path.home() / ".local/bin" / engine)


async def agy_model(cli, work):
    proc = await spawn(
        [cli, "--no-server", "--output-format", "json", "-p", "/model"], work
    )
    try:
        async with asyncio.timeout(15):
            raw, _ = await proc.communicate()
        model = json.loads(raw)["command"]["data"]["id"]
        if proc.returncode or not re.fullmatch(r"[\w./:+-]{1,150}", model):
            raise ValueError
        return model
    finally:
        await terminate(proc)


class StreamTurn(Transport):
    def __init__(self, request):
        super().__init__(request, None)
        self.engine = request["engine"]
        self.model = request.get("model")
        self.ready = False
        self.actual_model = None

    async def command(self, work):
        cli = self.request["path"]
        if not cli or not os.access(cli, os.X_OK):
            raise ProjectError("所选 CLI 不可执行，请重新检测主机")
        args = [cli, "--input-format", "stream-json", "--output-format", "stream-json"]
        if self.engine == "agy":
            self.model = self.model or await agy_model(cli, work)
            settings = {
                "agentMode": "",
                "toolPermission": "strict",
                "allowNonWorkspaceAccess": False,
                "permissions": {
                    "deny": [
                        action + "(*)"
                        for action in (
                            "command",
                            "read_file",
                            "write_file",
                            "read_url",
                            "execute_url",
                            "mcp",
                        )
                    ]
                },
            }
            args.extend(["--no-server", "--settings", json.dumps(settings)])
        else:
            args.extend(
                [
                    "-p",
                    "--verbose",
                    "--include-partial-messages",
                    "--restricted",
                    "--tools",
                    "",
                    "--strict-mcp-config",
                ]
            )
        if self.engine == "claude":
            args.append("--no-session-persistence")
        args.append("--disable-slash-commands")
        if self.model:
            args.extend(["--model", self.model])
        return args

    def prompt(self):
        prompt = self.request["prompt"]
        if self.request.get("schema"):
            prompt += "\nOutput only a JSON object satisfying: " + json.dumps(
                self.request["schema"]
            )
        return "Use no tools. Text only.\n" + prompt

    async def exchange(self, prompt):
        if self.engine == "agy":
            msg = {"event": "user", "message": {"content": prompt}}
        else:
            msg = {"type": "user", "message": {"role": "user", "content": prompt}}
        self.sent = True
        await self.send(**msg)
        while True:
            packet = await self.receive()
            kind = packet.get("event") if self.engine == "agy" else packet.get("type")
            if kind == "init":
                init = packet["init"]
                if (
                    init.get("permission_mode") != "strict"
                    or init.get("model") != self.model
                ):
                    raise ProjectError("agy 未确认工具隔离或指定模型")
                self.ready = True
            elif kind == "system" and packet.get("subtype") == "init":
                if packet.get("tools") or packet.get("mcp_servers"):
                    raise ProjectError("Claude Code 未禁用内置工具或 MCP")
                self.model = packet["model"]
                self.ready = True
            elif (
                kind == "system"
                and packet.get("subtype") == "api_retry"
                and packet.get("error_status") in (401, 403)
            ):
                raise ProjectError("Claude Code 认证失败，请检查 Worker 账号和服务配置")
            elif kind == "assistant":
                message = packet["message"]
                if any(c.get("type") == "tool_use" for c in message.get("content", [])):
                    raise ProjectError("CLI 请求了未开放的工具")
                if not packet.get("is_api_error_message") and message.get("model"):
                    if self.actual_model and self.actual_model != message["model"]:
                        raise ProjectError("Claude Code 在工具交互期间更换了模型")
                    self.actual_model = message["model"]
            elif kind == "result":
                if self.engine == "agy":
                    result = packet["result"]
                    ok, answer = result["status"] == "SUCCESS", result.get("response")
                else:
                    ok, answer = (
                        packet["subtype"] == "success" and not packet["is_error"],
                        packet.get("result"),
                    )
                if not ok:
                    raise ProjectError("CLI 未完成回答，请检查登录、模型和服务状态")
                if not self.ready:
                    raise ProjectError("CLI 未确认工具隔离，请检查 CLI 版本")
                if not self.model or not isinstance(answer, str) or not answer.strip():
                    raise ValueError
                return answer.replace("\0", "�")

    async def run(self):
        with tempfile.TemporaryDirectory(prefix="lumine-cli-") as work:
            args = await self.command(work)
            self.proc = await spawn(args, work)
            try:
                answer = await self.exchange(self.prompt())
                return [self.actual_model or self.model, self.engine, answer]
            finally:
                await terminate(self.proc)


async def execute(request, stop):
    return await run_turn(StreamTurn(request), stop)
