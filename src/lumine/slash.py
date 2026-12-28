"""Workbench command catalogue and Codex app-server operations (also shipped standalone)."""

import asyncio
import re
from datetime import UTC, datetime

if __package__:
    from .project_tools import ProjectError
else:
    from project_tools import ProjectError


COMMANDS = {
    "codex": {
        "/status": "查看剩余额度、重置时间和模型",
        "/usage": "查看账号历史 Token 消耗",
        "/model": "查看当前模型和推理强度",
        "/compact": "压缩上下文（已有会话）",
        "/help": "查看 Codex 工作台命令",
    },
    "agy": {
        "/status": "查看账号额度及已有会话的模型",
        "/usage": "查看各模型组剩余额度和重置时间",
        "/model": "查看当前所选模型",
        "/compact": "压缩上下文并生成会话检查点",
        "/help": "查看 agy 工作台命令",
    },
    "claude": {
        "/status": "查看模型、会话用量和估算费用",
        "/usage": "查看会话用量和估算费用",
        "/model": "查看当前 Claude 模型",
        "/compact": "压缩上下文并生成会话摘要",
        "/context": "查看各类内容占用的上下文",
        "/help": "查看 Claude Code 工作台命令",
    },
}


def parse(engine, content, thread):
    text = content.strip()
    if not text.startswith("/"):
        return None
    name = text.split(maxsplit=1)[0].lower()
    if name not in COMMANDS[engine]:
        # Keep absolute paths and parameterized skill prompts on the normal path.
        if text.lower() == name and re.fullmatch(r"/[a-z0-9_-]*", name):
            raise ValueError("不支持该命令，输入 /help 查看可用命令")
        return None
    if text.lower() != name:
        raise ValueError("此命令不接受参数，请单独发送")
    if name == "/compact" and not thread:
        raise ValueError("请在已有会话中压缩上下文")
    return name


async def codex_usage(turn):
    # A threadId requests a different report (estimated thread credits).
    try:
        async with asyncio.timeout(10):
            response = await turn.request_rpc(6, "account/usage/read", {})
    except (TimeoutError, ProjectError):
        raise ProjectError(
            "无法读取 Codex 历史 Token 消耗，请检查 CLI 版本和登录状态"
        ) from None
    summary = response.get("summary") or {}
    lines = []
    for field, label in (
        ("lifetimeTokens", "账号累计"),
        ("peakDailyTokens", "单日峰值"),
    ):
        value = summary.get(field)
        if value is not None:
            lines.append(f"{label}　{value:,} tokens")
    daily = response.get("dailyUsageBuckets") or []
    if daily:
        lines.append("近期每日消耗（tokens）")
        for row in sorted(daily, key=lambda r: r["startDate"], reverse=True)[:7]:
            lines.append(f"{row['startDate']}　{row['tokens']:,}")
    if not lines:
        raise ProjectError("Codex 暂未提供账号历史 Token 消耗")
    return "\n".join(lines)


def status(turn, thread):
    model = turn.model or "未知"
    if thread.get("reasoningEffort"):
        model += " · " + thread["reasoningEffort"]
    lines = [f"模型　{model}"]
    if turn.slash == "/model":
        return lines
    if turn.slash == "/status":
        lines.extend(
            [
                f"提供商　{turn.provider or '未知'}",
                f"会话　{turn.request.get('thread') or '新会话'}",
                f"目录　{turn.cwd}",
                f"审批　{thread.get('approvalPolicy') or '未知'}",
                f"沙箱　{(thread.get('sandbox') or {}).get('type') or '未知'}",
            ]
        )
    return lines


def quota(response):
    lines = []
    bucket = response.get("rateLimits") or {}
    for key in ("primary", "secondary"):
        window = bucket.get(key)
        if not window:
            continue
        mins = window.get("windowDurationMins")
        label = "额度"
        if mins:
            label = f"{mins} 分钟"
            if mins % 60 == 0:
                label = f"{mins // 60} 小时"
            if mins % 1440 == 0:
                label = f"{mins // 1440} 天"
        remaining = max(0, 100 - window["usedPercent"])
        line = f"{label}　剩余 {remaining:g}%"
        if reset := window.get("resetsAt"):
            line += f" · {datetime.fromtimestamp(reset, UTC):%m-%d %H:%M} UTC 重置"
        lines.append(line)
    return lines


async def codex_info(turn, thread, key):
    lines = status(turn, thread)
    if turn.slash != "/model":
        try:
            async with asyncio.timeout(10):
                response = await turn.request_rpc(
                    6, "account/rateLimits/read", {"threadId": key}
                )
            limits = quota(response)
        except (TimeoutError, ProjectError):
            limits = []
        if turn.usage:
            used = turn.usage["last"]["totalTokens"]
            size = turn.usage.get("modelContextWindow")
            lines.append(
                f"上下文　{used:,}" + (f" / {size:,}" if size else "") + " tokens"
            )
            lines.append(f"会话累计　{turn.usage['total']['totalTokens']:,} tokens")
        elif turn.request.get("thread"):
            lines.append("上下文用量暂不可用")
        lines.extend(limits or ["当前账号额度暂不可用"])
    return "\n".join(lines)


async def compact(turn, key):
    # The acknowledgement has no turn ID. Events may precede it, so do not
    # discard notifications while waiting for the response.
    turn.sent = True
    await turn.send(id=6, method="thread/compact/start", params={"threadId": key})
    started = None
    accepted = completed = False
    compacted = set()
    while not (accepted and completed):
        packet = await turn.receive()
        method = packet.get("method")
        if not method and packet.get("id") == 6:
            if "error" in packet:
                raise ProjectError("Codex 拒绝压缩，请核对会话和 CLI 版本")
            accepted = True
            continue
        p = packet.get("params", {})
        if p.get("threadId") != key:
            continue
        if method == "turn/started":
            started = p["turn"]["id"]
        elif method == "thread/compacted" or (
            method == "item/completed" and p["item"]["type"] == "contextCompaction"
        ):
            compacted.add(p["turnId"])
        elif method == "turn/completed" and started and p["turn"]["id"] == started:
            if p["turn"]["status"] != "completed" or started not in compacted:
                raise ProjectError("Codex 未确认压缩完成，请核对原生会话")
            completed = True
    return "Codex 已压缩上下文。"
