# /// script
# requires-python = ">=3.11"
# dependencies = ["websockets>=14,<17"]
# ///
"""Run on each execution machine using uv run src/lumine/worker.py."""

import asyncio
import json
import os
import random
import secrets
import signal
import sys
from pathlib import Path
from urllib.parse import urlsplit

import websockets

if __package__:
    from . import cli_turn, native_cli, native_turn, project_codex, project_tools
else:
    # The managed launcher uses python -I. Import only from this release.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import cli_turn
    import native_cli
    import native_turn
    import project_codex
    import project_tools

VERSION = "2.8.0"
PROTOCOL = "2"
ROOT = Path(__file__).resolve().parent


class UnknownExit(Exception):
    """A crash or timeout cannot attest to a remote model outcome."""


class Cancelled(Exception):
    """The wrapper confirmed that the CLI process was reaped."""


async def invoke(name, request, stop=None):
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        str(ROOT / name),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env={k: v for k, v in os.environ.items() if not k.startswith("LUMINE_")},
    )

    async def interrupt():
        await stop.wait()
        proc.stdin.close()

    watcher = None
    try:
        proc.stdin.write((json.dumps(request) + "\n").encode())
        await proc.stdin.drain()
        if stop is not None:
            watcher = asyncio.create_task(interrupt())
        data = await proc.stdout.read()
        if await proc.wait() == 130 and stop and stop.is_set():
            raise Cancelled
        if proc.returncode < 0 or proc.returncode in (124, 125, 130):
            raise UnknownExit
        if proc.returncode:
            raise ValueError
        return json.loads(data)
    finally:
        if watcher:
            watcher.cancel()
        proc.stdin.close()
        if proc.returncode is None:
            try:
                await asyncio.wait_for(proc.wait(), 5)
            except TimeoutError:
                proc.kill()
                await proc.wait()


async def serve(ws, path, dirs):
    jobs = {}
    refresh = asyncio.Event()

    questions = {}

    async def query(client, prompt, deliver):
        token = secrets.token_hex(16)
        key = (client, token)
        future = questions[key] = asyncio.get_running_loop().create_future()
        try:
            await deliver({"prompt": dict(prompt, token=token)})
            return await future
        finally:
            questions.pop(key, None)

    async def call(msg, ids, stop):
        result = {}
        await ws.send(json.dumps({"type": "started", **ids}))
        try:
            body = msg["payload"]
            directory = body.get("directory")
            if directory and directory not in dirs:
                raise ValueError
            request = {
                "path": path,
                "prompt": body["prompt"],
                "schema": body["schema"],
                "model": body.get("model"),
                "directory": directory or None,
                "timeout": body.get("timeout", 180),
            }
            if stop.is_set():
                raise Cancelled
            target = body.get("project")
            engine = body.get("engine", "codex")
            if engine not in ("codex", "agy", "claude"):
                raise project_tools.ProjectError("未知 CLI")
            if body.get("native_rsi"):

                async def question(data):
                    await ws.send(
                        json.dumps(
                            {"type": "question", **ids, **data}, ensure_ascii=False
                        )
                    )

                async def ask(prompt):
                    return await query(ids["id"], prompt, question)

                request.update(
                    engine=engine,
                    path=cli_turn.binary(engine, path),
                    project=target,
                    content=request["prompt"],
                    native_rsi=True,
                    ask=ask,
                )
                output = await native_turn.execute(request, None, stop)
            elif engine == "codex" and target is None:
                output = await invoke("codex_host.py", request, stop)
            else:
                seq = 0

                async def emit(kind, text):
                    nonlocal seq
                    seq += 1
                    await ws.send(
                        json.dumps(
                            {
                                "type": "delta",
                                **ids,
                                "seq": seq,
                                "kind": kind,
                                "text": text,
                            },
                            ensure_ascii=False,
                        )
                    )

                adapter = project_codex if engine == "codex" else cli_turn
                request.update(engine=engine, path=cli_turn.binary(engine, path))
                output = await adapter.execute(
                    dict(request, project=target), emit, stop
                )
            result = {"type": "result", "output": output}
        except (UnknownExit, project_codex.Unconfirmed, json.JSONDecodeError):
            result = {"type": "unknown"}
        except project_tools.ProjectError as exc:
            result = {"type": "failed", "error": str(exc)}
        except (Cancelled, project_codex.Stopped):
            result = {"type": "cancelled"}
        except (OSError, ValueError, TypeError, KeyError):
            result = {"type": "unknown" if stop.is_set() else "failed"}
        try:
            await ws.send(json.dumps({**result, **ids}))
        except websockets.ConnectionClosed:
            pass

    async def heartbeat():
        while True:
            data = await invoke(
                "probe.py",
                {
                    "path": path,
                    "directories": dirs,
                    "engines": {k: cli_turn.binary(k, path) for k in ("agy", "claude")},
                },
            )
            data["active"] = sum(ids is not None for ids, _, _ in jobs.values())
            data["projects"] = True
            pong = await ws.ping()
            data["latency"] = round(await asyncio.wait_for(pong, 5) * 1000)
            await ws.send(json.dumps({"type": "health", "data": data}))
            try:
                await asyncio.wait_for(refresh.wait(), 7)
                refresh.clear()
            except TimeoutError:
                pass

    readers = asyncio.Semaphore(4)
    executing = {}

    async def native(msg, stop):
        async def reply(data):
            await ws.send(
                json.dumps(
                    {"type": "native_reply", "id": msg["id"], "data": data},
                    ensure_ascii=False,
                )
            )

        async def emit(kind, text):
            await reply({"delta": text, "kind": kind})

        async def ask(prompt):
            return await query(msg["client_id"], prompt, reply)

        try:
            async with asyncio.timeout(msg["timeout"] + 5):
                if msg["op"] == "steer":
                    active = executing.get(msg["client_id"])
                    if (
                        not active
                        or active["directory_id"] != msg["directory_id"]
                        or active["agent_id"] != msg["agent_id"]
                        or active["engine"] != msg["engine"]
                        or any(
                            active["project"][k] != msg["project"][k]
                            for k in ("path", "identity")
                        )
                        or "steer" not in active
                    ):
                        raise project_tools.ProjectError("本轮已结束或会话已变化")
                    await active["steer"](msg["message_id"], msg["content"])
                    data = {"accepted": True}
                elif msg["op"] == "send":
                    msg["ask"] = ask
                    data = await native_cli.perform(msg, path, stop, emit, executing)
                else:
                    async with readers:
                        data = await native_cli.perform(
                            msg, path, stop, emit, executing
                        )
            if len(json.dumps(data, ensure_ascii=False).encode()) > 2500000:
                data = {"error": "会话列表过大，请在主机上整理历史"}
        except project_tools.ProjectError as exc:
            data = {"error": str(exc)}
        except project_codex.Stopped:
            data = {"error": "已停止生成"}
        except Exception:  # noqa: BLE001 -- no host exception text may cross the link
            data = (
                {"unknown": True, "error": "请核对主机上的执行结果"}
                if msg["op"] in ("send", "steer")
                else {"error": "无法读取原生历史，请检查 CLI 版本和 Worker 账号权限"}
            )
        await reply(data)

    def track(key, ids, stop, task):
        jobs[key] = (ids, stop, task)

        def finished(task):
            jobs.pop(key, None)
            if not task.cancelled():
                task.exception()

        task.add_done_callback(finished)

    async def listen():
        async for raw in ws:
            msg = json.loads(raw)
            if msg["type"] == "probe":
                refresh.set()
                continue
            key = msg["id"]
            if msg["type"] == "task_answer":
                if key in jobs and jobs[key][0] == {
                    k: msg[k] for k in ("id", "run_id", "epoch", "call_id")
                }:
                    future = questions.get((key, msg["token"]))
                    if future and not future.done():
                        future.set_result(
                            {"choice": msg["choice"], "text": msg["text"]}
                        )
                continue
            if msg["type"] == "native_answer":
                future = questions.get((msg["client_id"], msg["token"]))
                accepted = future is not None and not future.done()
                if accepted:
                    future.set_result({"choice": msg["choice"], "text": msg["text"]})
                await ws.send(
                    json.dumps(
                        {
                            "type": "native_reply",
                            "id": key,
                            "data": {"accepted": accepted},
                        }
                    )
                )
                continue
            if msg["type"] == "native_stop":
                if key in jobs:
                    jobs[key][1].set()
                continue
            if msg["type"] in ("native", "native_steer"):
                if msg["op"] == "send":
                    key = msg["client_id"]
                if key not in jobs:
                    stop = asyncio.Event()
                    track(
                        key,
                        {} if msg["op"] == "send" else None,
                        stop,
                        asyncio.create_task(native(msg, stop)),
                    )
                continue
            if msg["type"] == "validate":
                reply = {
                    "type": "validated",
                    "id": key,
                    "path": "",
                    "identity": "",
                    "error": "",
                }
                try:
                    reply.update(
                        await asyncio.to_thread(
                            project_tools.validate,
                            msg.get("path"),
                            msg.get("write", False),
                        )
                    )
                except project_tools.ProjectError as exc:
                    reply["error"] = str(exc)
                await ws.send(json.dumps(reply))
                continue
            ids = {k: msg[k] for k in ("id", "run_id", "epoch", "call_id")}
            if msg["type"] == "cancel" and key in jobs and ids == jobs[key][0]:
                jobs[key][1].set()
            elif msg["type"] == "call" and key not in jobs:
                stop = asyncio.Event()
                task = asyncio.create_task(call(msg, ids, stop))
                track(key, ids, stop, task)

    loops = [asyncio.create_task(f()) for f in (heartbeat, listen)]
    try:
        done, _ = await asyncio.wait(loops, return_when=asyncio.FIRST_COMPLETED)
        for j in done:
            if exc := j.exception():
                print("连接结束", type(exc).__name__, flush=True)
    finally:
        for j in loops:
            j.cancel()
        pending = list(jobs.values())
        for _, stop, _ in pending:
            stop.set()
        await asyncio.gather(
            *loops, *(job for _, _, job in pending), return_exceptions=True
        )


async def main():
    task = asyncio.current_task()
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)
    config = json.loads(sys.stdin.readline()) if sys.argv[1:] == ["--managed"] else {}
    url = config.get("url") or os.environ["LUMINE_WORKER_URL"]
    token = config.get("token") or os.environ["LUMINE_WORKER_TOKEN"]
    endpoint = urlsplit(url)
    if endpoint.username or endpoint.password or endpoint.query or endpoint.fragment:
        raise SystemExit("地址中不得包含凭据或查询参数")
    if endpoint.scheme != "wss" and not (
        endpoint.scheme == "ws"
        and endpoint.hostname in ("127.0.0.1", "localhost", "::1")
    ):
        raise SystemExit("远程连接请使用 wss")
    path = config.get("path") or os.getenv("LLM_CLI_CODEX_PATH")
    if path is None or (
        path == "~/.local/bin/codex"
        and not Path(path).expanduser().exists()
        and "LLM_CLI_CODEX_PATH" not in os.environ
    ):
        path = cli_turn.binary("codex", None)
    dirs = list(filter(None, os.getenv("LUMINE_WORKER_DIRS", "").split(os.pathsep)))
    delay = 1
    while True:
        since = asyncio.get_running_loop().time()
        try:
            async with websockets.connect(
                url,
                additional_headers={
                    "Authorization": "Bearer " + token,
                    "X-Lumine-Protocol": PROTOCOL,
                    "X-Lumine-Worker": VERSION,
                    "X-Lumine-Revision": config.get("revision", ""),
                },
                max_size=4 * 1024**2,
                ping_timeout=15,
            ) as ws:
                print("Worker 已连接", flush=True)
                await serve(ws, path, dirs)
        except (
            websockets.WebSocketException,
            OSError,
            TimeoutError,
            ValueError,
        ) as exc:
            print("Worker 已断开", type(exc).__name__, flush=True)
        if asyncio.get_running_loop().time() - since > 30:
            delay = 1
        await asyncio.sleep(random.uniform(0.5, 1.5) * delay)
        delay = min(40, delay * 2)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (asyncio.CancelledError, KeyboardInterrupt):
        pass
