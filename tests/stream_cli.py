#!/usr/bin/env python3
"""Deterministic stream-json fixture for agy and Claude Code. No network calls."""

import json
import sys
from pathlib import Path


def output(**fields):
    print(json.dumps(fields), flush=True)


def stream():
    if sys.argv[1:] == ["models"]:
        print("gemini-high\tGemini (High)\ngemini-low\tGemini (Low)\nplan\tPlan")
        return
    if "--version" in sys.argv:
        print("2.1.337")
        return
    if sys.argv[1:] == ["usage", "--json"]:
        output(status="SUCCESS", command={"name": "usage"}, response="quota remaining")
        return
    if "/compact" in sys.argv:
        assert sys.argv[1] == "--conversation"
        output(status="SUCCESS", conversation_id=sys.argv[2], response="")
        return
    if "/model" in sys.argv:
        output(command={"data": {"id": "agy-test"}})
        return
    if "acp" in sys.argv or "--permission-prompt-tool" in sys.argv:
        import uuid

        key = str(uuid.uuid4())
        acp = "acp" in sys.argv
        if acp:
            init = json.loads(input())
            output(id=init["id"], result={"protocolVersion": 1})
            start = json.loads(input())
            key = start["params"].get("sessionId", key)
            options = [
                {
                    "id": "model",
                    "currentValue": "plan",
                    "options": [{"value": "gemini"}, {"value": "plan"}],
                },
            ]
            output(
                id=start["id"],
                result={
                    "sessionId": key,
                    "configOptions": options,
                    "models": {"currentModelId": "agy-test"},
                },
            )
            if start["method"] == "session/load":
                output(
                    method="session/update",
                    params={
                        "sessionId": key,
                        "update": {
                            "sessionUpdate": "available_commands_update",
                            "availableCommands": [{"name": "usage"}],
                        },
                    },
                )
            call = json.loads(input())
            while call["method"] == "session/set_config_option":
                params = call["params"]
                assert params["sessionId"] == key
                if params["configId"] == "model":
                    options[0]["currentValue"] = params["value"]
                    options.append(
                        {
                            "id": "thought_level",
                            "currentValue": "high",
                            "options": [{"value": "high"}, {"value": "low"}],
                        }
                    )
                else:
                    assert params["configId"] == "thought_level"
                    options[1]["currentValue"] = params["value"]
                output(id=call["id"], result={"configOptions": options})
                call = json.loads(input())
            prompt = call["params"]["prompt"][0]["text"]
            if prompt == "LAB_MODELS":
                assert [o["currentValue"] for o in options] == ["gemini", "low"]
        else:
            if "--resume" in sys.argv:
                key = sys.argv[sys.argv.index("--resume") + 1]
            payload = json.loads(input())
            if payload["type"] == "control_request":
                assert payload["request"]["subtype"] == "initialize"
                output(
                    type="control_response",
                    response={
                        "request_id": "initialize",
                        "subtype": "success",
                        "response": {
                            "models": [
                                {
                                    "value": "opus",
                                    "displayName": "Test Opus",
                                    "supportedEffortLevels": ["high"],
                                    "supportsFastMode": True,
                                }
                            ],
                            "fast_mode_state": "on"
                            if "--settings" in sys.argv and not Path("no-fast").exists()
                            else "off",
                        },
                    },
                )
                if "--no-session-persistence" in sys.argv:
                    return
                payload = json.loads(input())
            prompt = payload["message"]["content"]
            if prompt == "LAB_MODELS":
                assert sys.argv[sys.argv.index("--model") + 1] == "opus"
                assert sys.argv[sys.argv.index("--effort") + 1] == "high"
                assert json.loads(sys.argv[sys.argv.index("--settings") + 1]) == {
                    "fastMode": True
                }
            output(
                type="system",
                subtype="init",
                session_id=key,
                model="claude-test",
                tools=["Bash"],
            )
        if prompt == "/context" and not acp:
            output(
                type="result",
                subtype="success",
                session_id=key,
                result="## Context Usage\n\n| Category | Tokens |\n|---|---|\n| Tools | 21 |",
            )
            return
        if prompt == "/compact" and not acp:
            assert "--resume" in sys.argv and "--no-session-persistence" not in sys.argv
            output(type="system", subtype="compact_boundary", session_id=key)
            output(type="result", subtype="success", session_id=key, result="")
            return
        if prompt == "/usage":
            if acp:
                output(
                    method="session/update",
                    params={
                        "sessionId": key,
                        "update": {
                            "sessionUpdate": "agent_message_chunk",
                            "content": {"type": "text", "text": "quota remaining"},
                        },
                    },
                )
                output(id=call["id"], result={"stopReason": "end_turn"})
            else:
                assert "--no-session-persistence" in sys.argv
                output(type="assistant", message={"model": "<synthetic>"})
                output(
                    type="result",
                    subtype="success",
                    session_id=key,
                    result="Estimated cost: $0",
                )
            return
        assert "不使用任何工具" not in prompt and "Use no tools" not in prompt
        with Path("native-rsi.txt").open("a") as log:
            log.write("A" if acp else "C")
        if acp and prompt == "LAB_RECONNECT":
            output(
                method="session/request_permission",
                id=77,
                params={
                    "sessionId": key,
                    "toolCall": {"title": "check resume"},
                    "options": [
                        {"optionId": "yes", "kind": "allow_once", "name": "once"}
                    ],
                },
            )
            assert json.loads(input())["result"]["outcome"]["optionId"] == "yes"
            Path("approved").write_text(key)
        if "独立评分员" in prompt:
            answer = json.dumps({"score": 80, "feedback": "good"})
        elif "探索策略设计者" in prompt:
            answer = json.dumps({"mode": "depth", "first": 1, "width": 1})
        else:
            answer = "native answer"
        if acp:
            output(
                method="session/update",
                params={
                    "sessionId": key,
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": answer},
                    },
                },
            )
            output(id=call["id"], result={"stopReason": "end_turn"})
        else:
            output(
                type="result",
                subtype="success",
                is_error=False,
                result=answer,
                session_id=key,
            )
        return
    agy = "--no-server" in sys.argv
    assert "--disable-slash-commands" in sys.argv
    if agy:
        settings = json.loads(sys.argv[sys.argv.index("--settings") + 1])
        assert (
            settings["toolPermission"] == "strict"
            and "command(*)" in settings["permissions"]["deny"]
        )
        output(event="init", init={"model": "agy-test", "permission_mode": "strict"})
    else:
        assert "--restricted" in sys.argv and "--strict-mcp-config" in sys.argv
        assert not sys.argv[sys.argv.index("--tools") + 1]
        output(
            type="system", subtype="init", model="claude-test", tools=[], mcp_servers=[]
        )
    for raw in sys.stdin:
        data = json.loads(raw)
        assert data["event" if agy else "type"] == "user"
        prompt = data["message"]["content"]
        assert "Use no tools. Text only." in prompt
        answer = "snapshot only"
        if agy:
            output(
                event="step_update",
                step_update={"step_type": "agent_response", "text_delta": answer},
            )
            output(event="result", result={"status": "SUCCESS", "response": answer})
        else:
            output(type="stream_event", event={"delta": {"text": answer}})
            output(type="assistant", message={"model": "claude-test", "content": []})
            output(type="result", subtype="success", is_error=False, result=answer)


if __name__ == "__main__":
    stream()
