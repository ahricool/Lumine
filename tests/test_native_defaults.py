"""Native sends must use the host CLI's project, settings, tools and raw prompt."""

import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from lumine import native_cli, project_codex
from lumine.project_tools import ProjectError, validate


@pytest.mark.parametrize("occupied", [True, False])
def test_codex_resume_error_label(occupied):
    thread = str(uuid4())
    message = (
        f"thread {thread} already has an active writer"
        if occupied
        else "invalid parameter: /private/project"
    )
    transport = project_codex.Transport({}, None)
    transport.send = AsyncMock()
    transport.receive = AsyncMock(
        return_value={"id": 2, "error": {"code": -32600, "message": message}}
    )
    with pytest.raises(ProjectError) as exc:
        asyncio.run(transport.request_rpc(2, "thread/resume", {"threadId": thread}))
    if occupied:
        assert str(exc.value) == (
            "该会话正被其他 Codex 客户端占用。请在原客户端关闭该会话后重试。"
        )
    else:
        assert str(exc.value) == "Codex 未能恢复该会话，请刷新会话列表后重试。"
    transport.send.assert_awaited_once()


@pytest.mark.parametrize("engine", ["codex", "agy", "claude"])
@pytest.mark.parametrize("resume", [False, True])
@pytest.mark.parametrize("policy", ["original", "empty", "higher"])
def test_native_defaults(engine, resume, policy, tmp_path, monkeypatch):
    root = tmp_path.resolve()
    key = str(uuid4())
    cli = root / engine
    cli.write_text("""#!/usr/bin/env python3
import json, sys, os
from pathlib import Path

def read():
    return json.loads(input())

def send(**packet):
    print(json.dumps(packet), flush=True)

def result(req, **result):
    send(id=req['id'], result=result)

key = os.environ['EXPECTED_KEY']
resume = os.environ['RESUME'] == 'True'
args = sys.argv[1:]
Path(os.environ['CAPTURE']).write_text(json.dumps(args))
assert Path.cwd() == Path(os.environ['CAPTURE']).parent
engine = Path(sys.argv[0]).name
policy = os.environ['TEST_POLICY']
if engine == 'codex':
    assert args == ['app-server', '--stdio']
    result(read(), userAgent='codex')
    assert read()['method'] == 'initialized'
    r = read()
    assert r['method'] == ('thread/resume' if resume else 'thread/start')
    opts = {'cwd': str(Path.cwd())}
    if resume:
        opts.update(threadId=key, excludeTurns=True)
    assert r['params'] == opts
    result(r, thread={'id': key}, cwd=opts['cwd'], model='local', modelProvider='local', sandbox={'type':'dangerFullAccess' if policy == 'higher' else 'readOnly'})
    r = read()
    if policy == 'empty':
        assert r['params']['sandboxPolicy'] == dict(type='workspaceWrite', writableRoots=[str(Path.cwd())], networkAccess=False)
    else:
        assert 'sandboxPolicy' not in r['params']
    assert r['params']['input'][0]['text'] == '/skill fix'
    result(r, turn={'id':'turn'})
    ids = dict(threadId=key, turnId='turn')
    send(method='item/commandExecution/requestApproval', id=77, params=dict(ids,command='echo hello'))
    assert read() == {'id':77,'result':{'decision':'accept'}}
    send(method='item/completed',params=dict(ids,item={'type':'agentMessage','text':'ok'}))
    send(method='turn/completed',params=dict(threadId=key,turn={'id':'turn','status':'completed'}))
elif engine == 'agy':
    assert args == ['acp']
    result(read(), protocolVersion=1, agentCapabilities={'loadSession':True})
    r = read()
    assert r['method'] == ('session/load' if resume else 'session/new')
    assert r['params']['cwd'] == str(Path.cwd())
    if resume:
        assert r['params']['sessionId'] == key
    result(r, sessionId=key, modes={'currentModeId': 'auto' if policy=='higher' else 'default', 'availableModes':[{'id':'accept-edits'}]})
    if policy == 'empty':
        r = read()
        assert r['method']=='session/set_mode' and r['params']==dict(sessionId=key,modeId='accept-edits')
        result(r)
    r = read()
    assert r['params'] == {'sessionId':key,'prompt':[{'type':'text','text':'/skill fix'}]}
    send(method='session/request_permission', id=77, params=dict(sessionId=key, toolCall={'title':'echo hello'},options=[{'optionId':'yes','kind':'allow_once','name':'once'}]))
    assert read()['result']['outcome']['optionId'] == 'yes'
    result(r,stopReason='end_turn')
else:
    assert args == ['-p','--verbose','--input-format','stream-json','--output-format','stream-json','--include-partial-messages','--permission-prompt-tool','stdio','--replay-user-messages'] + (['--resume',key] if resume else [])
    if policy != 'original':
        r = read()
        assert r['request']['subtype']=='initialize'
        send(type='control_response',response={'subtype':'success','request_id':r['request_id'],'response':{'current_permission_mode':'auto' if policy=='higher' else 'default'}})
        if policy == 'empty':
            r = read()
            assert r['request']==dict(subtype='set_permission_mode',mode='acceptEdits')
            send(type='control_response',response={'subtype':'success','request_id':r['request_id']})
    assert read()['message']['content'] == '/skill fix'
    send(type='system',subtype='init',session_id=key,tools=['Bash'],mcp_servers=[{'name':'local'}])
    send(type='assistant',message={'content':[{'type':'tool_use','name':'Bash'}]})
    send(type='control_request',request_id='77',request={'subtype':'can_use_tool','tool_name':'Bash','input':{'command':'echo hello'}})
    assert read()['response']['response'] == {'behavior':'allow','updatedInput':{'command':'echo hello'}}
    send(type='result',subtype='success',is_error=False,result='ok',session_id=key)
""")
    cli.chmod(0o700)
    monkeypatch.setenv("LLM_CLI_" + engine.upper() + "_PATH", str(cli))
    monkeypatch.setenv("EXPECTED_KEY", key)
    monkeypatch.setenv("RESUME", str(resume))
    monkeypatch.setenv("TEST_POLICY", policy)
    monkeypatch.setenv("CAPTURE", str(root / "args.json"))

    async def history(*args):
        return {}

    monkeypatch.setattr(native_cli, "history", history)
    msg = {
        "engine": engine,
        "op": "send",
        "client_id": str(uuid4()),
        "directory_id": 1,
        "agent_id": 1,
        "project": dict(
            validate(str(root), True), write=True, auto_edit=policy != "original"
        ),
        "content": "/skill fix",
        "thread": key if resume else None,
        "timeout": 5,
    }
    events = []

    async def emit(kind, delta):
        events.append((kind, delta))

    async def ask(prompt):
        assert "echo hello" in str(prompt)
        events.append(("ask", prompt))
        return {"choice": "allow"}

    msg["ask"] = ask
    try:
        response = asyncio.run(
            native_cli.perform(msg, str(cli), asyncio.Event(), emit, {})
        )
    except Exception as exc:
        raise AssertionError((root / "args.json").read_text()) from exc
    assert response == {"thread": key}
    assert any(k == "ask" for k, _ in events)


@pytest.mark.parametrize(
    "mode", ["read-only", "workspace-write", "danger-full-access", None]
)
def test_legacy_codex_uses_project_policy(tmp_path, monkeypatch, mode):
    import json

    from lumine.native_turn import NativeTurn

    home = tmp_path / ".codex"
    monkeypatch.setenv("CODEX_HOME", str(home))
    sessions = home / "sessions"
    sessions.mkdir(parents=True)
    path = sessions / "thread.jsonl"
    key = str(uuid4())
    meta = {
        "id": key,
        "originator": "lumine",
        "base_instructions": {
            "text": "You are a coding assistant. Answer in the user's language."
        },
        "dynamic_tools": [{"name": "list_files"}],
    }
    row = {"id": key, "path": str(path)}
    path.write_text(json.dumps({"type": "session_meta", "payload": meta}) + "\n")
    assert native_cli.legacy_codex_thread(row)
    assert not native_cli.legacy_codex_thread(dict(row, id=str(uuid4())))
    meta["originator"] = "codex-tui"
    path.write_text(json.dumps({"type": "session_meta", "payload": meta}) + "\n")
    assert not native_cli.legacy_codex_thread(row)
    root = str(tmp_path.resolve())
    turn = NativeTurn({"project": dict(validate(root, True), write=True)}, None)

    async def rpc(number, method, params):
        assert params["cwd"] == root
        if method == "config/read":
            return {"config": {"approval_policy": "on-request", "sandbox_mode": mode}}
        assert method == "thread/start" and params["ephemeral"]
        return {
            "approvalPolicy": "on-request",
            "activePermissionProfile": {"id": "company"},
            "sandbox": {"type": "readOnly"},
        }

    turn.request_rpc = rpc
    result = asyncio.run(turn.legacy_defaults())
    assert result == {
        "approvalPolicy": "on-request",
        **({"sandbox": mode} if mode else {"permissions": "company"}),
    }


def test_agy_review_after_tool_uses_only_final_message():
    from lumine.native_turn import NativeTurn

    turn = NativeTurn({"native_rsi": True, "schema": {"type": "object"}}, None)
    turn.sent = True
    updates = [
        {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": "Checking files..."},
        },
        {"sessionUpdate": "tool_call", "toolCallId": "read"},
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "read",
            "status": "completed",
        },
        {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": '{"score":'},
        },
        {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": '88,"feedback":"ok"}'},
        },
    ]
    packets = iter(
        [
            {"method": "session/update", "params": {"update": update}}
            for update in updates
        ]
        + [{"id": 3, "result": {"stopReason": "end_turn"}}]
    )

    async def send(**packet):
        assert packet["method"] == "session/prompt"

    async def receive():
        return next(packets)

    turn.send = send
    turn.receive = receive
    asyncio.run(turn.agy_rpc(3, "session/prompt"))
    assert turn.final == '{"score":88,"feedback":"ok"}'


@pytest.mark.parametrize("engine", ["agy", "claude"])
def test_queued_prompts_share_process_and_wait_for_last_reply(
    engine, tmp_path, monkeypatch
):
    root = tmp_path.resolve()
    cli = root / engine
    monkeypatch.setenv("LLM_CLI_" + engine.upper() + "_PATH", str(cli))
    cli.write_text("""#!/usr/bin/env python3
import json, sys, uuid
def read():
    return json.loads(input())
def send(**data):
    print(json.dumps(data), flush=True)
key = str(uuid.uuid4())
if sys.argv[1] == "acp":
    send(id=read()["id"], result={"protocolVersion":1})
    send(id=read()["id"], result={"sessionId":key})
    prompts = [read() for _ in range(3)]
    a,b,c = [p["params"]["prompt"][0]["text"] for p in prompts]
    assert [b,c] == ["b"+a, "c"+a]
    assert all(p["params"]["sessionId"] == key for p in prompts)
    for p in prompts[:2]:
        send(id=p["id"], result={"stopReason":"end_turn"})
    send(method="session/update", params=dict(sessionId=key,update=dict(
        sessionUpdate="agent_message_chunk", content=dict(type="text", text="last"))))
    send(id=prompts[-1]["id"], result={"stopReason":"end_turn"})
else:
    assert "--replay-user-messages" in sys.argv
    a = read()["message"]["content"]
    send(type="system",subtype="init",session_id=key)
    b,c = read(),read()
    assert [p["message"]["content"] for p in [b,c]] == ["b"+a,"c"+a]
    send(type="result",subtype="success",session_id=key)
    send(type="user",uuid=b["uuid"],isReplay=True)
    send(type="system",subtype="init",session_id=key)
    send(type="user",uuid=c["uuid"],isReplay=True)
    send(type="stream_event",event={"delta":{"text":"last"}})
    send(type="result",subtype="success",session_id=key)
""")
    cli.chmod(0o700)
    active = {}
    ready = asyncio.Barrier(2)

    async def conversation(content):
        events = []
        call = str(uuid4())

        async def emit(kind, text):
            events.append((kind, text))
            if kind == "ready":
                await ready.wait()
                for message in ("b", "c"):
                    await active[call]["steer"](str(uuid4()), message + content)

        msg = {
            "engine": engine,
            "op": "send",
            "client_id": call,
            "directory_id": 1,
            "agent_id": 1,
            "project": dict(validate(str(root), True), write=True),
            "content": content,
            "timeout": 5,
        }
        result = await native_cli.perform(msg, None, asyncio.Event(), emit, active)
        assert events == [("ready", result["thread"]), ("text", "last")]
        return result["thread"]

    async def run():
        async with asyncio.timeout(8):
            first, second = await asyncio.gather(conversation("A"), conversation("B"))
        assert first != second
        assert not active

    asyncio.run(run())


def test_unknown_claude_mode_is_not_downgraded(tmp_path):
    from lumine.native_turn import NativeTurn

    request = {
        "project": {"path": str(tmp_path), "write": True, "auto_edit": True},
        "content": "test",
    }
    turn = NativeTurn(request, None)
    turn.claude_control = AsyncMock(return_value={})
    turn.send = AsyncMock()
    turn.receive = AsyncMock(
        return_value={
            "type": "result",
            "subtype": "success",
            "session_id": str(uuid4()),
        }
    )
    asyncio.run(turn.claude())
    turn.claude_control.assert_awaited_once_with("initialize")
