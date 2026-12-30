"""Discover native model options without creating a conversation or sending a prompt."""

import json
import re

if __package__:
    from .project_tools import ProjectError
else:
    from project_tools import ProjectError


MODEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:/+@\[\]-]{0,149}")
EFFORT = re.compile(r"[a-z][a-z0-9_-]{0,31}")


def option(model, label, efforts, fast=False):
    return {
        "model": model,
        "label": (label or model)[:160],
        "efforts": [e for e in efforts if EFFORT.fullmatch(e)],
        "fast": fast,
    }


def validate(selection, models):
    for item in models:
        if selection["model"] == item["model"]:
            if selection.get("effort") and selection["effort"] not in item["efforts"]:
                raise ProjectError("该模型不支持所选推理强度，请重新选择")
            if selection.get("fast") is not None and not item["fast"]:
                raise ProjectError("当前模型或账号不支持 Fast，请重新选择")
            return
    raise ProjectError("模型不可用，请重新读取主机模型列表")


async def codex(turn):
    models = []
    cursor = None
    for i in range(20):
        page = await turn.request_rpc(
            100 + i, "model/list", {"cursor": cursor} if cursor else {}
        )
        for row in page["data"]:
            model = row["model"]
            if row.get("hidden") or not MODEL.fullmatch(model):
                continue
            tiers = row.get("serviceTiers") or []
            fast = any(t.get("id") == "priority" for t in tiers)
            models.append(
                option(
                    model,
                    row.get("displayName"),
                    [
                        e["reasoningEffort"]
                        for e in row.get("supportedReasoningEfforts", [])
                    ],
                    fast
                    or (not tiers and "fast" in row.get("additionalSpeedTiers", [])),
                )
            )
        cursor = page.get("nextCursor")
        if not cursor:
            break
    return models


def claude(init):
    return [
        option(
            row["value"],
            row.get("displayName"),
            row.get("supportedEffortLevels") or [],
            row.get("supportsFastMode") is True
            and init.get("fast_mode_disabled_reason") in (None, "preference"),
        )
        for row in init.get("models", [])
        if MODEL.fullmatch(row["value"])
    ]


def claude_args(choice):
    model = choice.get("model", "")
    effort = choice.get("effort")
    # Never pass an option, path to settings, or raw browser JSON to the CLI.
    if not MODEL.fullmatch(model) or (
        effort is not None and not EFFORT.fullmatch(effort)
    ):
        raise ProjectError("无效的模型或推理强度")
    args = ["--model", model]
    if effort:
        args.extend(["--effort", effort])
    if choice.get("fast") is not None:
        args.extend(["--settings", json.dumps({"fastMode": choice["fast"] is True})])
    return args


def agy(text):
    # 'agy models' is stateless. ACP session/new would leave an empty session
    # every time the user opened a picker. Verify actual choices in ACP on send.
    models = {}
    for line in text.splitlines():
        model, separator, label = line.strip().partition("\t")
        if not separator or not MODEL.fullmatch(model):
            continue
        match = re.fullmatch(
            r"(.+) \((None|Low|Medium|High|XHigh|Max)\)", label, re.IGNORECASE
        )
        effort = match[2].lower() if match else ""
        if match and model.endswith("-" + effort):
            model = model.removesuffix("-" + effort)
            item = models.setdefault(model, option(model, match[1], []))
            item["efforts"].append(effort)
        else:
            models[model] = option(model, label, [])
    return list(models.values())


async def set_agy(turn, key, result, choice):
    if choice.get("fast") is not None:
        raise ProjectError("agy 不支持 Fast")
    for n, (name, value) in enumerate(
        [("model", choice["model"]), ("thought_level", choice.get("effort"))], 10
    ):
        if value is None:
            continue
        options = {c["id"]: c for c in result.get("configOptions", [])}
        current = options.get(name, {})
        if value not in {o["value"] for o in current.get("options", [])}:
            raise ProjectError("agy 不支持所选模型或推理强度，请重新选择")
        if current.get("currentValue") == value:
            continue
        result = await turn.agy_rpc(
            n, "session/set_config_option", sessionId=key, configId=name, value=value
        )
        if not any(
            c["id"] == name and c.get("currentValue") == value
            for c in result.get("configOptions", [])
        ):
            raise ProjectError("agy 未确认模型设置，请重新选择")
