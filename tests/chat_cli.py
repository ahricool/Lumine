#!/usr/bin/env python3
"""Deterministic app-server fixture. All project IO goes through Worker tools."""

import json
import re
import select
import sys
import time
from pathlib import Path

THREAD = "fixture-thread"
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
        elif method == "turn/start":
            prompt = req["params"]["input"][0]["text"]
            send(id=req["id"], result={"turn": {"id": TURN, "status": "inProgress"}})
            text = "读取项目文件中…\n\n"
            send(
                method="item/agentMessage/delta",
                params=dict(IDS, itemId="msg", delta=text),
            )
            actions = re.findall(r"LAB_[A-Z]+", prompt)
            action = actions[-1] if actions else ""
            delay = {"LAB_SLOW": 12, "LAB_DELAY": 1.8}.get(action, 0.08)
            if select.select([sys.stdin], [], [], delay)[0]:
                return
            body = answer(prompt)
            send(
                method="item/agentMessage/delta",
                params=dict(IDS, itemId="msg", delta=body),
            )
            item = {
                "type": "agentMessage",
                "id": "msg",
                "text": text + body,
                "phase": "final_answer",
            }
            if native:
                row["preview"] = row.get("preview", prompt)
                row["turns"].append(
                    {
                        "items": [
                            {"type": "userMessage", "content": req["params"]["input"]},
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
