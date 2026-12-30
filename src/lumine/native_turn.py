"""Native workbench and RSI adapters. The CLI owns tools, prompts and permission policy."""

import asyncio
import json
import os
import tempfile
from contextlib import ExitStack
from uuid import UUID

if __package__:
    from . import model_options, project_codex, slash
    from .project_tools import ProjectError, terminate
else:
    import model_options
    import project_codex
    import slash
    from project_tools import ProjectError, terminate


def command(engine, path, thread, *, replay=False):
    cli = os.path.expanduser(path)
    if engine == "codex":
        return [cli, "app-server", "--stdio"]
    if engine == "agy":
        return [cli, "acp"]
    if engine != "claude":
        raise ProjectError("未知 CLI")
    args = [
        cli,
        "-p",
        "--verbose",
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--include-partial-messages",
        "--permission-prompt-tool",
        "stdio",
    ]
    if replay:
        args.append("--replay-user-messages")
    if thread:
        args.extend(["--resume", thread])
    return args


def details(data):
    return json.dumps(data, ensure_ascii=False, indent=2)


class TurnPreview:
    """Bounded display state, discarded with the running CLI request."""

    def __init__(self, msg):
        self.after_id = msg.get("after_id")
        self.questions = []
        self.remaining = 96_000
        self.version = 0
        self.truncated = False
        self.question(msg["client_id"], msg["content"])

    def take(self, text):
        self.version += 1
        value = text[: self.remaining]
        # Also bound the number of tiny frames sent through the encrypted relay.
        self.remaining = max(0, self.remaining - len(value) - 1)
        if len(value) < len(text):
            self.truncated = True
        return value

    def question(self, key, text):
        if len(self.questions) >= 128 or self.truncated:
            self.truncated = True
            return
        self.questions.append(
            {"id": key, "content": self.take(text), "sent": True, "replies": []}
        )

    def append(self, kind, text, after=None, segment=None):
        if self.truncated:
            return
        question = self.questions[-1 if after is None else after]
        parts = question["replies"]
        if (
            kind == "text"
            and parts
            and parts[-1]["kind"] == kind
            and parts[-1]["segment"] == segment
        ):
            parts[-1]["content"] += self.take(text)
        else:
            self.remaining = max(0, self.remaining - 128)
            parts.append({"kind": kind, "content": self.take(text), "segment": segment})

    def snapshot(self, known, ready):
        version = self.version * 4 + 2 * int(self.truncated) + int(ready)
        if known == version:
            return {"unchanged": True}
        return {
            "version": version,
            "questions": self.questions,
            "afterId": self.after_id,
            "ready": ready,
            "truncated": self.truncated,
        }


class NativeTurn(project_codex.Transport):
    model = None
    provider = None
    final = ""

    def __init__(self, request, emit):
        super().__init__(request, emit)
        self.slash = request.get("slash")
        self.discover = request.get("op") == "models"
        self.selection = (
            request.get("selection")
            if not self.slash and request.get("op") == "send"
            else None
        )
        self.models = []
        self.auto_edit = bool(
            self.project
            and self.project.write
            and not self.slash
            and request["project"].get("auto_edit") is True
        )
        self.usage = None
        self.agy_commands = None
        self.seen = set()
        self.acks = {}
        self.inputs = {}
        self.prompts = set()
        self.replays = set()

    async def receive(self):
        packet = await super().receive()
        if self.slash and packet.get("method") == "thread/tokenUsage/updated":
            params = packet["params"]
            if (
                self.request.get("thread")
                and params.get("threadId") == self.request["thread"]
            ):
                self.usage = params.get("tokenUsage")
        if self.slash and packet.get("method") == "session/update":
            params = packet["params"]
            update = params["update"]
            if (
                params.get("sessionId") == self.request.get("thread")
                and update["sessionUpdate"] == "available_commands_update"
            ):
                self.agy_commands = {c["name"] for c in update["availableCommands"]}
        return packet

    async def ready(self):
        if self.slash:
            return
        if self.request.get("native") and self.emit and "steer" not in self.request:
            self.request["steer"] = self.steer
            await self.emit("ready", self.request["native_id"])

    async def steer(self, message_id, content):
        # Only the original receive loop reads stdout, including RPC responses.
        if message_id in self.seen:
            raise ProjectError("重复的追加请求，请核对原生会话")
        self.project.check()
        self.seen.add(message_id)
        key = self.request["native_id"]
        text = [{"type": "text", "text": content}]
        if self.request["engine"] == "codex":
            self.inputs[message_id] = content
            ack = self.acks[message_id] = asyncio.get_running_loop().create_future()
            try:
                await self.send(
                    id=message_id,
                    method="turn/steer",
                    params={
                        "threadId": key,
                        "expectedTurnId": self.turn_id,
                        "input": text,
                    },
                )
                if not await ack:
                    raise ProjectError("Codex 未确认追加消息，请核对原生会话")
            finally:
                self.inputs.pop(message_id, None)
                self.acks.pop(message_id, None)
        elif self.request["engine"] == "agy":
            rpc_id = 3 + len(self.seen)
            self.prompts.add(rpc_id)
            await self.send(
                jsonrpc="2.0",
                id=rpc_id,
                method="session/prompt",
                params={"sessionId": key, "prompt": text},
            )
        else:
            self.replays.add(message_id)
            await self.send(
                type="user",
                uuid=message_id,
                message={"role": "user", "content": content},
            )

        if self.request["engine"] != "codex" and "preview" in self.request:
            self.request["preview"].question(message_id, content)

    @property
    def cwd(self):
        return self.project.root if self.project else self.scratch

    def identify(self, key):
        if not isinstance(key, str) or str(UUID(key)) != key:
            raise ProjectError("CLI 未返回有效会话 ID")
        if key != (self.request.get("thread") or self.request.get("native_id") or key):
            raise ProjectError("CLI 返回了其他会话")
        self.request["native_id"] = key

    async def ask(self, title, detail, *, question=False, options=None):
        return await self.request["ask"](
            {
                "title": title,
                "detail": detail,
                "question": question,
                "options": options or [],
            }
        )

    async def approve(self, title, detail):
        reply = await self.ask(title, detail)
        return reply["choice"] == "allow"

    async def questions(self, questions):
        answers = {}
        for q in questions:
            reply = await self.ask(
                q.get("header") or "Agent 提问",
                q["question"],
                question=True,
                options=[o["label"] for o in q.get("options") or []],
            )
            if reply["choice"] != "answer":
                return {}
            answers[q.get("id") or q["question"]] = reply["text"]
        return answers

    async def codex_request(self, packet):
        method, p, key = packet["method"], packet["params"], packet["id"]
        if method == "item/tool/call":
            # Codex can retain old dynamic tool names in a resumed transcript.
            # Do not run them outside the CLI's own permission policy.
            await self.send(
                id=key,
                result={
                    "success": False,
                    "contentItems": [
                        {
                            "type": "inputText",
                            "text": "Legacy Lumine tool retired. Use the native Codex tools for this project.",
                        }
                    ],
                },
            )
            return
        if method in (
            "item/commandExecution/requestApproval",
            "item/fileChange/requestApproval",
        ):
            fields = {
                k: v
                for k, v in p.items()
                if v is not None
                and k
                in (
                    "reason",
                    "command",
                    "cwd",
                    "grantRoot",
                    "networkApprovalContext",
                    "additionalPermissions",
                    "kind",
                )
            }
            if method == "item/fileChange/requestApproval":
                fields["changes"] = self.changes.get(p.get("itemId"), [])
            allowed = p.get("availableDecisions")
            ok = (not allowed or "accept" in allowed) and await self.approve(
                "Codex 请求修改文件"
                if "fileChange" in method
                else "Codex 请求执行操作",
                details(fields),
            )
            result = {"decision": "accept" if ok else "decline"}
        elif method == "item/permissions/requestApproval":
            ok = await self.approve("Codex 请求本轮权限", details(p["permissions"]))
            result = {"permissions": p["permissions"] if ok else {}, "scope": "turn"}
        elif method == "item/tool/requestUserInput":
            answers = await self.questions(p["questions"])
            result = {"answers": {k: {"answers": [v]} for k, v in answers.items()}}
        elif method == "mcpServer/elicitation/request":
            data = None
            if p.get("mode") == "form":
                reply = await self.ask(
                    "MCP 请求填写数据（JSON）", details(p), question=True
                )
                if reply["choice"] == "answer":
                    try:
                        data = json.loads(reply["text"])
                    except ValueError:
                        pass
                ok = isinstance(data, dict)
            else:
                ok = await self.approve("MCP 请求确认", details(p))
            result = {
                "action": "accept" if ok else "decline",
                "content": data if ok else None,
                "_meta": None,
            }
        else:
            await self.send(
                id=key, error={"code": -32601, "message": "Unsupported client method"}
            )
            return
        await self.send(id=key, result=result)

    async def legacy_defaults(self):
        # Codex persists the old read-only / never pair across thread/resume.
        # Resolve this project's current policy instead of guessing a write level.
        cwd = self.cwd
        config = (await self.request_rpc(4, "config/read", {"cwd": cwd}))["config"]
        policy = config.get("approval_policy")
        profile = config.get("default_permissions")
        mode = config.get("sandbox_mode")
        if not policy or not (profile or mode):
            defaults = await self.request_rpc(
                5, "thread/start", {"cwd": cwd, "ephemeral": True}
            )
            policy = defaults["approvalPolicy"]
            profile = (defaults.get("activePermissionProfile") or {}).get("id")
            mode = {
                "workspaceWrite": "workspace-write",
                "readOnly": "read-only",
                "dangerFullAccess": "danger-full-access",
            }.get(defaults["sandbox"]["type"])
        if profile:
            return {"permissions": profile, "approvalPolicy": policy}
        if mode:
            return {"sandbox": mode, "approvalPolicy": policy}
        raise ProjectError("无法解析本机 Codex 权限，请新建会话")

    async def codex(self):
        await self.request_rpc(
            1,
            "initialize",
            {
                "clientInfo": {
                    "name": "lumine",
                    "title": "Lumine",
                    "version": "2.15.0",
                },
                "capabilities": {"experimentalApi": True},
            },
        )
        await self.send(method="initialized")
        if self.discover or self.selection:
            self.models = await model_options.codex(self)
            if self.discover:
                return
            model_options.validate(self.selection, self.models)
        if self.slash == "/usage":
            self.final = await slash.codex_usage(self)
            return
        params = {"cwd": self.cwd}
        resume = self.request.get("thread")
        if resume:
            params.update(threadId=resume, excludeTurns=True)
            if self.request.get("legacy_codex"):
                params.update(await self.legacy_defaults())
        elif self.slash:
            params["ephemeral"] = True
        thread = await self.request_rpc(
            2, "thread/resume" if resume else "thread/start", params
        )
        if thread.get("cwd") != self.cwd:
            raise ProjectError("Codex 执行目录不符")
        self.model, self.provider = thread.get("model"), thread.get("modelProvider")
        key = thread["thread"]["id"]
        self.identify(key)
        if self.project:
            self.project.check()
        if self.slash:
            if self.slash == "/compact":
                self.final = await slash.compact(self, key)
            else:
                self.final = await slash.codex_info(self, thread, key)
            return
        self.changes = {}
        # Use the effective policy returned by the CLI, including on resume.
        # Do not replace named profiles or downgrade an already writable session.
        sandbox = thread.get("sandbox") or {}
        profile = thread.get("activePermissionProfile") or {}
        overrides = {}
        if choice := self.selection:
            overrides["model"] = choice["model"]
            if choice.get("effort"):
                overrides["effort"] = choice["effort"]
            if choice.get("fast") is not None:
                overrides["serviceTier"] = "priority" if choice["fast"] else "default"
        if (
            self.auto_edit
            and sandbox.get("type") == "readOnly"
            and profile.get("id") in (None, ":read-only")
        ):
            overrides["sandboxPolicy"] = {
                "type": "workspaceWrite",
                "writableRoots": [self.cwd],
                "networkAccess": sandbox.get("networkAccess", False),
            }
        self.sent = True
        started = await self.request_rpc(
            3,
            "turn/start",
            {
                "threadId": key,
                **overrides,
                "input": [{"type": "text", "text": self.request["content"]}],
            },
        )
        turn = self.turn_id = started["turn"]["id"]
        # Follow-up HTTP responses and the text stream may reach the browser
        # out of order. Count acknowledgements on the one ordered CLI reader.
        accepted = segment = segment_after = 0
        last_item = None
        await self.ready()
        while True:
            packet = await self.receive()
            method = packet.get("method")
            p = packet.get("params") or {}
            if not method and packet.get("id") in self.acks:
                ack = self.acks[packet["id"]]
                if not ack.done():
                    ok = (packet.get("result") or {}).get("turnId") == turn
                    if ok:
                        accepted += 1
                        if "preview" in self.request:
                            self.request["preview"].question(
                                packet["id"], self.inputs[packet["id"]]
                            )
                    ack.set_result(ok)
                continue
            if "id" in packet and method:
                await self.codex_request(packet)
                continue
            if (
                p.get("threadId") != key
                or p.get("turnId", p.get("turn", {}).get("id")) != turn
            ):
                continue
            if method == "item/agentMessage/delta" and self.emit:
                # A steer acknowledged mid-sentence must not split an item.
                item_id = p.get("itemId")
                if item_id != last_item:
                    last_item = item_id
                    segment += 1
                    segment_after = accepted
                await self.emit(
                    "text",
                    p["delta"],
                    after=segment_after if item_id else accepted,
                    segment=segment,
                )
            elif method == "item/started" and p["item"]["type"] == "fileChange":
                self.changes[p["item"]["id"]] = p["item"].get("changes", [])
            elif method == "item/completed":
                item = p["item"]
                if item["type"] == "agentMessage" and item.get("phase") != "commentary":
                    self.final = item["text"]
            elif method == "turn/completed":
                if p["turn"]["status"] != "completed":
                    raise ProjectError("Codex 未完成本轮，请核对原生会话")
                return

    async def agy_rpc(self, n, method, **params):
        await self.send(jsonrpc="2.0", id=n, method=method, params=params)
        self.prompts.add(n)
        if method == "session/prompt":
            await self.ready()
        while True:
            packet = await self.receive()
            if packet.get("id") in self.prompts and "method" not in packet:
                self.prompts.remove(packet["id"])
                if "error" in packet:
                    raise ProjectError("agy 未完成请求，请检查原生会话和登录状态")
                # agy can finish the earlier RPC before either answer arrives.
                if self.prompts and packet["result"].get("stopReason") == "end_turn":
                    continue
                return packet["result"]
            p = packet.get("params") or {}
            expected = self.request.get("native_id") or self.request.get("thread")
            if expected and p.get("sessionId", expected) != expected:
                raise ProjectError("agy 返回了其他会话")
            if packet.get("method") == "session/update" and self.sent:
                update = p["update"]
                # ACP can emit a progress message before invoking a tool. Only
                # the final response is the structured review or policy.
                if update["sessionUpdate"] == "tool_call" and self.request.get(
                    "schema"
                ):
                    self.final = ""
                if (
                    update["sessionUpdate"] == "agent_message_chunk"
                    and update["content"]["type"] == "text"
                ):
                    text = update["content"]["text"]
                    if self.slash or self.request.get("native_rsi"):
                        self.final += text
                    if self.emit:
                        await self.emit("text", text)
            elif packet.get("method") == "session/request_permission":
                options = {o["kind"]: o["optionId"] for o in p["options"]}
                ok = "allow_once" in options and await self.approve(
                    "agy 请求执行操作", details(p["toolCall"])
                )
                choice = options.get("allow_once" if ok else "reject_once")
                outcome = (
                    {"outcome": "selected", "optionId": choice}
                    if choice is not None
                    else {"outcome": "cancelled"}
                )
                await self.send(
                    jsonrpc="2.0", id=packet["id"], result={"outcome": outcome}
                )
            elif "id" in packet and "method" in packet:
                await self.send(
                    jsonrpc="2.0",
                    id=packet["id"],
                    error={"code": -32601, "message": "Unsupported client method"},
                )

    async def agy(self):
        await self.agy_rpc(1, "initialize", protocolVersion=1, clientCapabilities={})
        key = self.request.get("thread")
        params = {"cwd": self.cwd, "mcpServers": []}
        if key:
            result = await self.agy_rpc(2, "session/load", sessionId=key, **params)
        else:
            result = await self.agy_rpc(2, "session/new", **params)
        self.model = ((result or {}).get("models") or {}).get("currentModelId")
        key = (result or {}).get("sessionId", key)
        self.identify(key)
        if self.project:
            self.project.check()
        if self.selection:
            await model_options.set_agy(self, key, result, self.selection)
        if self.auto_edit:
            modes = (result or {}).get("modes") or {}
            current = modes.get("currentModeId")
            options = {m["id"] for m in modes.get("availableModes", [])}
            if not current:
                for option in (result or {}).get("configOptions", []):
                    if option.get("id") == "mode":
                        current = option.get("currentValue")
                        options = {o["value"] for o in option.get("options", [])}
                        break
            if current == "default" and "accept-edits" in options:
                await self.agy_rpc(
                    4, "session/set_mode", sessionId=key, modeId="accept-edits"
                )
        if self.slash == "/model":
            self.final = f"当前模型　{self.model or '未知'}"
            return
        if self.slash:
            # agy announces commands immediately after session/load. Older
            # versions may treat /usage as an ordinary prompt instead.
            try:
                async with asyncio.timeout(5):
                    while self.agy_commands is None:
                        await self.receive()
            except TimeoutError:
                raise ProjectError("agy 未提供命令列表，请检查 CLI 版本") from None
            if "usage" not in self.agy_commands:
                raise ProjectError("当前 agy 不支持 /usage，请更新 CLI")
        self.sent = True
        result = await self.agy_rpc(
            3,
            "session/prompt",
            sessionId=key,
            prompt=[
                {
                    "type": "text",
                    "text": "/usage" if self.slash else self.request["content"],
                }
            ],
        )
        if result.get("stopReason") != "end_turn":
            raise ProjectError("agy 提前结束，请核对原生会话")

    def agy_args(self):
        # ACP starts a session even for a quota lookup. Use the stateless
        # subcommand before the first turn. Compact only the verified UUID.
        cli = os.path.expanduser(self.request["path"])
        if self.slash == "/compact":
            return [
                cli,
                "--conversation",
                self.request["thread"],
                "--output-format",
                "json",
                "-p",
                "/compact",
            ]
        if self.slash == "/model":
            return [cli, "--output-format", "json", "-p", "/model"]
        return [cli, "usage", "--json"]

    async def agy_command(self):
        raw, _ = await self.proc.communicate()
        if self.proc.returncode:
            raise ProjectError("agy 命令失败，请检查版本、登录和会话状态")
        result = json.loads(raw)
        if result.get("status") != "SUCCESS":
            raise ProjectError("agy 未完成命令")
        self.final = result.get("response") or ""
        if self.slash == "/compact":
            self.identify(result.get("conversation_id"))
            if not self.final.strip():
                self.final = "agy 已完成上下文压缩。"
        elif (
            self.slash == "/model"
            and (result.get("command") or {}).get("name") != "model"
        ):
            raise ProjectError("agy 未返回模型信息")

    async def claude_request(self, packet):
        req = packet["request"]
        response = {"subtype": "success", "request_id": packet["request_id"]}
        if req["subtype"] == "can_use_tool":
            name, data = req["tool_name"], req["input"]
            if name == "AskUserQuestion":
                answers = await self.questions(data["questions"])
                ok = bool(answers)
                data = dict(data, answers=answers)
            else:
                ok = await self.approve("Claude Code 请求使用 " + name, details(data))
            response["response"] = (
                {"behavior": "allow", "updatedInput": data}
                if ok
                else {"behavior": "deny", "message": "User declined"}
            )
        else:
            response.update(subtype="error", error="Unsupported client request")
        await self.send(type="control_response", response=response)

    async def claude_control(self, method, **params):
        await self.send(
            type="control_request",
            request_id=method,
            request={"subtype": method, **params},
        )
        while True:
            packet = await self.receive()
            if packet.get("type") == "control_request":
                await self.claude_request(packet)
            if packet.get("type") != "control_response":
                continue
            reply = packet["response"]
            if reply.get("request_id") != method:
                continue
            if reply.get("subtype") != "success":
                raise ProjectError("Claude Code 无法配置会话，请检查版本和权限")
            return reply.get("response") or {}

    async def claude(self):
        if self.auto_edit or self.discover or self.selection:
            init = await self.claude_control("initialize")
            if self.discover:
                self.models = model_options.claude(init)
                return
            if self.selection:
                model_options.validate(self.selection, model_options.claude(init))
                if (
                    self.selection.get("fast") is False
                    and init.get("fast_mode_state") != "off"
                ):
                    raise ProjectError("Claude Code 未确认标准速度，请检查主机设置")
                if self.selection.get("fast") and init.get("fast_mode_state") != "on":
                    raise ProjectError(
                        "Claude Code 未启用 Fast，请检查账号或关闭 Fast 后重试"
                    )
            if self.auto_edit and init.get("current_permission_mode") in (
                "default",
                "manual",
            ):
                await self.claude_control("set_permission_mode", mode="acceptEdits")
        compacted = False
        self.sent = True
        content = (
            "/usage"
            if self.slash == "/status"
            else self.slash or self.request["content"]
        )
        await self.send(type="user", message={"role": "user", "content": content})
        while True:
            packet = await self.receive()
            kind = packet.get("type")
            if kind == "system" and packet.get("subtype") == "init":
                self.identify(packet["session_id"])
                self.model = packet.get("model")
                await self.ready()
            elif kind == "user" and packet.get("isReplay"):
                self.replays.discard(packet.get("uuid"))
            elif (
                self.slash == "/compact"
                and kind == "system"
                and packet.get("subtype") == "compact_boundary"
            ):
                self.identify(packet["session_id"])
                compacted = True
            elif kind == "assistant" and not self.slash:
                self.model = packet["message"].get("model") or self.model
            elif kind == "control_request":
                await self.claude_request(packet)
            elif kind == "stream_event":
                text = packet["event"].get("delta", {}).get("text")
                if text and self.emit:
                    await self.emit("text", text)
            elif kind == "result":
                if packet.get("is_error") or packet.get("subtype") != "success":
                    raise ProjectError(
                        "Claude Code 未完成本轮，请检查原生会话和登录状态"
                    )
                self.identify(packet["session_id"])
                # Claude may combine several queued user inputs in one reply.
                if self.replays:
                    continue
                self.final = packet.get("result") or ""
                if self.slash == "/compact" and compacted and not self.final.strip():
                    self.final = "Claude Code 已压缩上下文。"
                return

    async def run(self):
        with ExitStack() as stack:
            if self.project:
                stack.enter_context(self.project)
            elif self.request.get("native_rsi"):
                self.scratch = os.path.realpath(
                    stack.enter_context(
                        tempfile.TemporaryDirectory(
                            prefix="lumine-rsi-", dir=self.request.get("directory")
                        )
                    )
                )
            else:
                raise ProjectError("缺少项目目录")
            engine = self.request["engine"]
            args = command(
                engine,
                self.request["path"],
                self.request.get("thread"),
                replay=self.request.get("native", False),
            )
            standalone = (
                engine == "agy"
                and self.slash
                and (self.slash == "/compact" or not self.request.get("thread"))
            )
            if standalone:
                args = self.agy_args()
            if engine == "agy" and self.discover:
                args = [self.request["path"], "models"]
            if engine == "claude" and self.selection:
                args.extend(model_options.claude_args(self.selection))
            if engine == "claude" and (
                self.discover or (self.slash and self.slash != "/compact")
            ):
                args.append("--no-session-persistence")
            self.proc = await project_codex.spawn(args, self.cwd)
            try:
                if self.discover and engine == "agy":
                    raw, _ = await self.proc.communicate()
                    if not self.proc.returncode:
                        self.models = model_options.agy(raw.decode())
                    return
                if standalone:
                    self.sent = self.slash == "/compact"
                    await self.agy_command()
                    return
                run = {"codex": self.codex, "agy": self.agy, "claude": self.claude}
                try:
                    await run[engine]()
                finally:
                    self.request.pop("steer", None)
                    for ack in self.acks.values():
                        if not ack.done():
                            ack.set_result(False)
                # Allow hooks and transcript/index writes to finish before reaping.
                self.proc.stdin.close()
                async with asyncio.timeout(10):
                    await self.proc.stdout.read()
                    if await self.proc.wait():
                        raise OSError
            finally:
                await terminate(self.proc)


async def execute(request, emit, stop):
    turn = NativeTurn(request, None if request.get("slash") else emit)
    await project_codex.run_turn(turn, stop)
    if turn.slash:
        output = turn.final.strip()
        if not output:
            raise ProjectError("Agent 未返回命令结果，请核对 CLI 版本和原生会话")
        if turn.slash == "/status" and request["engine"] in ("agy", "claude"):
            title = (
                "新会话 · 账号额度"
                if request["engine"] == "agy" and not request.get("thread")
                else f"当前模型　{turn.model or '未知'}"
            )
            output = f"{title}\n{output}"
        return output[:80000] + ("\n[显示已截断]" if len(output) > 80000 else "")
    if request.get("native_rsi"):
        if not turn.model or not turn.final.strip():
            raise ProjectError("原生 Agent 未返回模型或最终回答，请检查会话记录")
        answer = turn.final.strip()
        if (
            request.get("schema")
            and answer.startswith(("```json\n", "```\n"))
            and answer.endswith("```")
        ):
            answer = answer.split("\n", 1)[1][:-3].strip()
        return [turn.model, turn.provider or request["engine"], answer]
