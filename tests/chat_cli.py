#!/usr/bin/env python3
"""Deterministic app-server fixture. Native sessions use the CLI working directory."""

import json
import re
import select
import sys
import time
from pathlib import Path

THREAD = "00000000-0000-4000-8000-000000000001"
TURN = "fixture-turn"
IDS = {"threadId": THREAD, "turnId": TURN}


def send(**data):
    print(json.dumps(data), flush=True)


def read():
    return json.loads(input())


def tool(name, arguments, key):
    send(
        id=key,
        method="item/tool/call",
        params=dict(IDS, tool=name, arguments=arguments, callId=str(key)),
    )
    result = read()["result"]
    return result["success"], result["contentItems"][0]["text"]


def answer(prompt):
    action = (re.findall(r"LAB_[A-Z]+", prompt) or [""])[-1]
    ok, body = tool("read_file", {"path": "README.md"}, 1)
    assert ok
    if action in ("LAB_WRITE", "LAB_LOST"):
        time.sleep(0.4)
        ok, _ = tool("write_file", {"path": "README.md", "content": body + "!"}, 2)
        if action == "LAB_LOST":
            sys.exit(1)
        return "已写入" if ok else "只读"
    if action == "LAB_LONG":
        return "长回复" * 1000
    if action == "LAB_MEMORY":
        return (re.findall("MARK-[0-9a-f]{16}", prompt) or ["未找到"])[-1]
    if action == "LAB_HTML":
        return '<img src=x onerror="window.bad=1">[x](javascript:alert(1))'
    return body


def ordered_turn(prompt, row, dest):
    items = [{"type": "userMessage", "content": [{"type": "text", "text": prompt}]}]
    row["turns"].append({"items": items})

    def progress(key, *parts, phase="commentary"):
        for part in parts:
            send(
                method="item/agentMessage/delta",
                params=dict(IDS, itemId=key, delta=part),
            )
        item = {
            "type": "agentMessage",
            "id": key,
            "text": "".join(parts),
            "phase": phase,
        }
        send(method="item/completed", params=dict(IDS, item=item))
        items.append(item)

    # The first steer is acknowledged halfway through an existing message.
    send(
        method="item/agentMessage/delta", params=dict(IDS, itemId="start", delta="首次")
    )
    for i in (1, 2):
        extra = read()
        assert extra["method"] == "turn/steer"
        send(id=extra["id"], result={"turnId": TURN})
        if i == 1:
            send(
                method="item/agentMessage/delta",
                params=dict(IDS, itemId="start", delta="进度。"),
            )
            items.append({"type": "agentMessage", "id": "start", "text": "首次进度。"})
        items.append({"type": "userMessage", "content": extra["params"]["input"]})
        progress(str(i), f"第{i}次", "补充后。")
        if i == 1:
            progress("extra", "独立进度。")
            # The history watcher can see a partial transcript before completion.
            dest.write_text(json.dumps(row))
    time.sleep(0.8)
    progress("final", "本轮结论。", phase="final_answer")
    dest.write_text(json.dumps(row))
    send(
        method="turn/completed",
        params={"threadId": THREAD, "turn": {"id": TURN, "status": "completed"}},
    )


def app_server():
    import uuid

    global THREAD
    store = Path.home() / ".fixture-history"
    native = False
    for raw in sys.stdin:
        req = json.loads(raw)
        method = req.get("method")
        if method == "initialize":
            send(id=req["id"], result={"userAgent": "codex/0.179.0"})
        elif method == "thread/list":
            paths = req["params"]["cwd"]
            rows = [json.loads(f.read_text()) for f in store.glob("*.json")]
            send(id=req["id"], result={"data": [r for r in rows if r["cwd"] in paths]})
        elif method == "thread/turns/list":
            row = json.loads(
                (store / (req["params"]["threadId"] + ".json")).read_text()
            )
            send(id=req["id"], result={"data": row["turns"][::-1]})
        elif method in ("thread/start", "thread/resume"):
            native = not req["params"].get("ephemeral", False)
            if native:
                store.mkdir(exist_ok=True)
                THREAD = req["params"].get("threadId", str(uuid.uuid4()))
                IDS["threadId"] = THREAD
                dest = store / (THREAD + ".json")
                row = (
                    json.loads(dest.read_text())
                    if dest.exists()
                    else {
                        "id": THREAD,
                        "updatedAt": int(time.time()),
                        "status": {"type": "idle"},
                        "cwd": req["params"]["cwd"],
                        "turns": [],
                    }
                )

            send(
                id=req["id"],
                result={
                    "thread": {"id": THREAD},
                    "model": "lab-model",
                    "modelProvider": "test",
                    "cwd": req["params"]["cwd"],
                    "isolatedDynamicTools": True,
                    "sandbox": {"type": "readOnly"},
                },
            )
        elif method == "account/usage/read":
            assert req["params"] == {} and not native
            send(
                id=req["id"],
                result={
                    "summary": {"lifetimeTokens": 123456, "peakDailyTokens": 35000},
                    "dailyUsageBuckets": [
                        {"startDate": "2026-10-01", "tokens": 1234},
                        {"startDate": "2026-10-02", "tokens": 0},
                    ],
                },
            )
        elif method == "account/rateLimits/read":
            send(
                id=req["id"],
                result={
                    "rateLimits": {
                        "primary": {"usedPercent": 21, "windowDurationMins": 300}
                    }
                },
            )
        elif method == "thread/compact/start":
            assert req["params"] == {"threadId": THREAD}
            send(
                method="turn/started", params={"threadId": THREAD, "turn": {"id": TURN}}
            )
            send(id=req["id"], result={})
            send(
                method="item/completed",
                params=dict(IDS, item={"type": "contextCompaction"}),
            )
            send(
                method="turn/completed",
                params={
                    "threadId": THREAD,
                    "turn": {"id": TURN, "status": "completed"},
                },
            )
        elif method == "turn/start":
            prompt = req["params"]["input"][0]["text"]
            send(id=req["id"], result={"turn": {"id": TURN, "status": "inProgress"}})
            if native and "LAB_ORDER" in prompt:
                ordered_turn(prompt, row, dest)
                continue
            text = "读取项目文件中…\n\n"
            send(
                method="item/agentMessage/delta",
                params=dict(IDS, itemId="msg", delta=text),
            )
            actions = re.findall(r"LAB_[A-Z]+", prompt)
            action = actions[-1] if actions else ""
            if "冻结的对话背景" in prompt or "独立评分员" in prompt:
                action = ""
            additions = []
            if action == "LAB_STALE":
                extra = read()
                assert extra["method"] == "turn/steer"
                send(
                    id=extra["id"],
                    error={"code": -32602, "message": "Turn is complete"},
                )
            if action == "LAB_STEER":
                for _ in range(2):
                    extra = read()
                    assert extra["method"] == "turn/steer"
                    assert extra["params"]["threadId"] == IDS["threadId"]
                    assert extra["params"]["expectedTurnId"] == TURN
                    additions.append(extra["params"]["input"])
                    send(id=extra["id"], result={"turnId": TURN})
            delay = {"LAB_SLOW": 12, "LAB_DELAY": 1.8}.get(action, 0.08)
            if select.select([sys.stdin], [], [], delay)[0]:
                return
            if native:
                assert Path.cwd() == Path(row["cwd"])
                assert not prompt.startswith("The project is remote.")
                assert "不使用任何工具" not in prompt
                body = (
                    Path("README.md").read_text()
                    if Path("README.md").exists()
                    else "scratch"
                )
                if action == "LAB_NEW":
                    policy = req["params"]["sandboxPolicy"]
                    assert policy["type"] == "workspaceWrite"
                    assert policy["writableRoots"] == [str(Path.cwd())]
                    with Path("created.txt").open("a") as f:
                        f.write("x")
                marker = Path("rsi.txt")
                if "独立评分员" in prompt:
                    body = json.dumps({"score": 85, "feedback": "check"})
                    phase = "E"
                elif "探索策略设计者" in prompt:
                    body = json.dumps({"mode": "depth", "first": 1, "width": 1})
                    phase = "R"
                else:
                    phase = "P"
                if action == "LAB_RSI" and not marker.exists():
                    send(
                        id=77,
                        method="item/commandExecution/requestApproval",
                        params=dict(IDS, command="echo hello"),
                    )
                    assert read()["result"]["decision"] == "accept"
                if marker.exists() or action == "LAB_RSI":
                    with marker.open("a") as f:
                        f.write(phase)
                if action == "LAB_LOST":
                    Path("README.md").write_text(body + "!")
                    sys.exit(1)
                if additions:
                    body = " + ".join(a[0]["text"] for a in additions)
                if action == "LAB_HTML":
                    body = '<img src=x onerror="window.bad=1">[x](javascript:alert(1))'
                if action == "LAB_APPROVE":
                    send(
                        id=77,
                        method="item/commandExecution/requestApproval",
                        params=dict(IDS, command="echo hello", cwd=row["cwd"]),
                    )
                    decision = read()["result"]["decision"]
                    send(
                        id=78,
                        method="item/tool/requestUserInput",
                        params=dict(
                            IDS,
                            questions=[
                                {
                                    "id": "q",
                                    "question": "Which file?",
                                    "options": [{"label": "README.md"}],
                                }
                            ],
                        ),
                    )
                    choice = read()["result"]["answers"]["q"]["answers"][0]
                    body = decision + " " + choice
            else:
                body = answer(prompt)
            send(
                method="item/agentMessage/delta",
                params=dict(IDS, itemId="msg", delta=body),
            )
            item = {
                "type": "agentMessage",
                "id": "msg",
                "text": body if native and phase in ("E", "R") else text + body,
                "phase": "final_answer",
            }
            if native:
                row["preview"] = row.get("preview", prompt)
                history = []
                if action == "LAB_TIMES":
                    # Allow for a small clock skew between the Worker and browser.
                    now = int(time.time() * 1000) - 10000
                    history = [
                        {"type": "agentMessage", "text": f"早期消息 {i}"}
                        for i in range(52)
                    ]
                    for minutes in [1500, 120, 12, 7, 1]:
                        history.append(
                            {
                                "type": "agentMessage",
                                "text": f"间隔测试 {minutes}",
                                "completedAtMs": now - minutes * 60000,
                            }
                        )
                    history.append(
                        {
                            "type": "userMessage",
                            "content": [{"type": "text", "text": "插入的用户消息"}],
                            "startedAtMs": now - 30000,
                        }
                    )
                    item["completedAtMs"] = now
                row["turns"].append(
                    {
                        "items": [
                            {"type": "userMessage", "content": req["params"]["input"]},
                            *({"type": "userMessage", "content": a} for a in additions),
                            *history,
                            item,
                        ]
                    }
                )
                dest.write_text(json.dumps(row))
            send(method="item/completed", params=dict(IDS, item=item))
            send(
                method="turn/completed",
                params={
                    "threadId": THREAD,
                    "turn": {"id": TURN, "status": "completed"},
                },
            )


def cli():
    if "--version" in sys.argv:
        print("codex-cli 0.179.0")
    elif "mcp" in sys.argv:
        print("[]")
    elif "app-server" in sys.argv:
        app_server()
    elif "exec" in sys.argv:
        prompt = sys.stdin.read()
        print("model: lab-model\nprovider: test\nuser", file=sys.stderr)
        schema = Path("schema.json")
        if not schema.exists():
            found = "fixture-README" if "fixture-README" in prompt else "RSI 回填"
            Path("answer.txt").write_text(found)
            return
        response = {
            "Review": {"score": 85, "feedback": "补充测试"},
            "Policy": {"mode": "depth", "first": 1, "width": 1},
        }[json.loads(schema.read_text())["title"]]
        Path("answer.txt").write_text(json.dumps(response))


if __name__ == "__main__":
    cli()
