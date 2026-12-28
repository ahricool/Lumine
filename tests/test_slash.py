"""Native commands must survive transcript refresh without starting a chat turn."""

import asyncio
from pathlib import Path
from uuid import uuid4

import pytest

from lumine import native_cli
from lumine.project_tools import ProjectError, validate


def run_command(root, engine, content, thread=None):
    events = []

    async def emit(kind, value):
        events.append(kind)

    msg = {
        "engine": engine,
        "op": "send",
        "content": content,
        "thread": thread,
        "project": dict(validate(str(root.resolve()), True), write=True),
        "directory_id": 1,
        "agent_id": 1,
        "timeout": 6,
        "client_id": str(uuid4()),
    }
    result = asyncio.run(
        native_cli.perform(
            msg,
            str(Path(__file__).with_name("chat_cli.py").resolve()),
            asyncio.Event(),
            emit,
            {},
        )
    )
    assert not events
    assert "thread" not in result
    return result["output"]


@pytest.mark.parametrize(
    "engine,command,expected",
    [
        ("codex", "/status", "lab-model"),
        ("agy", "/usage", "remaining"),
        ("claude", "/usage", "Estimated cost"),
    ],
)
def test_command_before_first_message(tmp_path, monkeypatch, engine, command, expected):
    monkeypatch.setenv("HOME", str(tmp_path))
    path = str(Path(__file__).with_name("stream_cli.py").resolve())
    monkeypatch.setenv("LLM_CLI_" + engine.upper() + "_PATH", path)
    assert expected in run_command(tmp_path, engine, command)
    with pytest.raises(ProjectError, match="已有会话"):
        run_command(tmp_path, engine, "/compact")


def test_unsupported_and_argument_handling(tmp_path):
    from lumine.slash import parse

    for value in ("/stat", "/status now", "/compact\ncontinue", "/"):
        with pytest.raises(ProjectError):
            run_command(tmp_path, "codex", value)
    assert parse("codex", " /STATUS ", None) == "/status"
    for text in ("/Users/me/code", "解释 /usage", "/skill fix"):
        assert parse("agy", text, None) is None


def test_compact_existing_thread(tmp_path, monkeypatch):
    import json

    monkeypatch.setenv("HOME", str(tmp_path))
    key = str(uuid4())
    folder = tmp_path / ".fixture-history"
    folder.mkdir()
    (folder / (key + ".json")).write_text(
        json.dumps(
            {"id": key, "cwd": str(tmp_path.resolve()), "updatedAt": 1, "turns": []}
        )
    )
    status = run_command(tmp_path, "codex", "/status", key)
    assert "剩余 79%" in status and "123,456" not in status
    for session in (key, None):
        usage = run_command(tmp_path, "codex", "/usage", session)
        assert "123,456" in usage and "35,000" in usage
        assert "2026-10-02　0" in usage and "剩余" not in usage
        assert usage.index("2026-10-02") < usage.index("2026-10-01")
    assert "已压缩" in run_command(tmp_path, "codex", "/compact", key)
    with pytest.raises(ProjectError, match="不存在"):
        run_command(tmp_path, "codex", "/compact", str(uuid4()))


@pytest.mark.parametrize("engine", ["agy", "claude"])
def test_loaded_commands_and_empty_compaction_result(tmp_path, monkeypatch, engine):
    key = str(uuid4())
    path = str(Path(__file__).with_name("stream_cli.py").resolve())
    monkeypatch.setenv("LLM_CLI_" + engine.upper() + "_PATH", path)
    row = native_cli.session(key, "existing", "", revision="1")
    if engine == "agy":
        monkeypatch.setattr(native_cli, "agy_index", lambda root: [row])
    else:
        monkeypatch.setattr(native_cli, "claude", lambda root, thread: [row])
    status = run_command(tmp_path, engine, "/status", key)
    assert engine + "-test" in status
    assert ("quota remaining" if engine == "agy" else "Estimated cost") in status
    assert "压缩" in run_command(tmp_path, engine, "/compact", key)


def test_codex_compact_needs_completion_in_same_thread():
    from lumine.slash import compact

    class Rpc:
        async def send(self, **kwargs):
            assert kwargs["method"] == "thread/compact/start"
            self.packets = iter(
                [
                    {"id": 6, "result": {}},
                    {
                        "method": "turn/started",
                        "params": {"threadId": "a", "turn": {"id": "t"}},
                    },
                    {
                        "method": "thread/compacted",
                        "params": {"threadId": "b", "turnId": "t"},
                    },
                    {
                        "method": "turn/completed",
                        "params": {
                            "threadId": "a",
                            "turn": {"id": "t", "status": "completed"},
                        },
                    },
                ]
            )

        async def receive(self):
            return next(self.packets)

    with pytest.raises(ProjectError, match="未确认压缩"):
        asyncio.run(compact(Rpc(), "a"))


def test_old_worker_and_steering_do_not_dispatch(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from lumine import native

    store = SimpleNamespace(
        session=lambda: nullcontext(SimpleNamespace(execute=lambda _: None))
    )
    target = {
        "directory_id": 1,
        "agent_id": 1,
        "client_id": uuid4(),
        "content": "/status",
    }
    directory = {"spec": {"engine": "codex"}, "worker_minor": 8}
    monkeypatch.setattr(native, "target", lambda *a: (directory, "link"))
    monkeypatch.setattr(native, "can_control", lambda *a: True)
    with pytest.raises(ValueError, match="2.9.0"):
        native.prepare(store, 1, native.Send(**target), "send")
    directory["worker_minor"] = 9
    with pytest.raises(ValueError, match="等待当前回复"):
        native.prepare(store, 1, native.Steer(**target, message_id=uuid4()), "steer")


def test_claude_compact_control_rows(tmp_path, monkeypatch):
    import json
    import re

    root = str(tmp_path.resolve())
    home = tmp_path / "cli"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    key = str(uuid4())
    folder = home / "projects" / re.sub("[^a-zA-Z0-9]", "-", root)
    folder.mkdir(parents=True)
    with (folder / (key + ".jsonl")).open("w") as f:
        for content, flags in [
            ("actual prompt", {}),
            ("summary", {"isCompactSummary": True}),
            ("<command-name>/compact</command-name>", {}),
            ("<local-command-stdout>Compacted </local-command-stdout>", {}),
            ("<command-name>/compact</command-name>", {"promptSource": "user"}),
        ]:
            print(
                json.dumps(
                    {
                        "sessionId": key,
                        "type": "user",
                        "cwd": root,
                        "message": {"content": content},
                        **flags,
                    }
                ),
                file=f,
            )
    assert [m["content"] for m in native_cli.claude(root, key)[0]["messages"]] == [
        "actual prompt",
        "<command-name>/compact</command-name>",
    ]


def test_help_distinguishes_commands_by_engine(tmp_path):
    from lumine.slash import COMMANDS

    for name in ("/usage", "/status", "/model"):
        assert len({items[name] for items in COMMANDS.values()}) == 3
    for engine, usage, status in [
        ("codex", "Token", "剩余额度"),
        ("agy", "剩余额度", "模型"),
        ("claude", "费用", "模型"),
    ]:
        assert usage in COMMANDS[engine]["/usage"]
        assert status in COMMANDS[engine]["/status"]
        help_text = run_command(tmp_path, engine, "/help")
        for name, hint in COMMANDS[engine].items():
            assert f"{name}　{hint}" in help_text


@pytest.mark.parametrize("engine", ["agy", "claude"])
def test_status_does_not_mask_missing_reply(tmp_path, monkeypatch, engine):
    # Simulate the CLI finishing with no usage text.
    cli = tmp_path / "empty"
    cli.write_text("""#!/usr/bin/env python3
import sys,json
if 'usage' in sys.argv:
    print(json.dumps({'status':'SUCCESS','response':''}))
else:
    input()
    key='00000000-0000-4000-8000-000000000001'
    print(json.dumps(dict(type='system',subtype='init',session_id=key,model='mock')),flush=True)
    print(json.dumps(dict(type='result',subtype='success',session_id=key,result='')),flush=True)
""")
    cli.chmod(0o700)
    monkeypatch.setenv("LLM_CLI_" + engine.upper() + "_PATH", str(cli))
    with pytest.raises(ProjectError, match="未返回"):
        run_command(tmp_path, engine, "/status")


def test_null_usage_is_not_zero():
    from lumine.slash import codex_usage

    class Empty:
        async def request_rpc(self, *args):
            return {"summary": {"lifetimeTokens": None}, "dailyUsageBuckets": None}

    with pytest.raises(ProjectError, match="暂未提供"):
        asyncio.run(codex_usage(Empty()))
