# /// script
# requires-python = ">=3.11"
# dependencies = ["websockets>=14,<17"]
# ///
"""Run on each execution machine using uv run src/lumine/worker.py."""

import asyncio
import json
import os
import signal
import sys
from pathlib import Path
from urllib.parse import urlsplit

import websockets

ROOT = Path(__file__).resolve().parent


async def invoke(name, request):
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        str(ROOT / name),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env={k: v for k, v in os.environ.items() if not k.startswith("LUMINE_")},
    )
    try:
        proc.stdin.write((json.dumps(request) + "\n").encode())
        await proc.stdin.drain()
        data = await proc.stdout.read()
        if await proc.wait():
            raise ValueError
        return json.loads(data)
    finally:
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

    async def call(msg):
        key = msg["id"]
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
            }
            output = await invoke("codex_host.py", request)
        except (OSError, ValueError, TypeError, KeyError):
            output = None
        try:
            await ws.send(json.dumps({"type": "result", "id": key, "output": output}))
        except websockets.ConnectionClosed:
            pass

    async def heartbeat():
        while True:
            data = await invoke("probe.py", {"path": path, "directories": dirs})
            pong = await ws.ping()
            data["latency"] = round(await asyncio.wait_for(pong, 5) * 1000)
            await ws.send(json.dumps({"type": "health", "data": data}))
            try:
                await asyncio.wait_for(refresh.wait(), 7)
                refresh.clear()
            except TimeoutError:
                pass

    async def listen():
        async for raw in ws:
            msg = json.loads(raw)
            if msg["type"] == "probe":
                refresh.set()
                continue
            key = msg["id"]
            if msg["type"] == "cancel" and key in jobs:
                jobs[key].cancel()
            elif msg["type"] == "call" and key not in jobs:
                jobs[key] = asyncio.create_task(call(msg))
                jobs[key].add_done_callback(lambda j, k=key: jobs.pop(k, None))

    loops = [asyncio.create_task(f()) for f in (heartbeat, listen)]
    try:
        done, _ = await asyncio.wait(loops, return_when=asyncio.FIRST_COMPLETED)
        for j in done:
            if exc := j.exception():
                print("连接结束", type(exc).__name__, flush=True)
    finally:
        for j in [*loops, *jobs.values()]:
            j.cancel()
        await asyncio.gather(*loops, *jobs.values(), return_exceptions=True)


async def main():
    task = asyncio.current_task()
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)
    url = os.environ["LUMINE_WORKER_URL"]
    token = os.environ["LUMINE_WORKER_TOKEN"]
    endpoint = urlsplit(url)
    if endpoint.username or endpoint.password or endpoint.query or endpoint.fragment:
        raise SystemExit("地址中不得包含凭据或查询参数")
    if endpoint.scheme != "wss" and not (
        endpoint.scheme == "ws"
        and endpoint.hostname in ("127.0.0.1", "localhost", "::1")
    ):
        raise SystemExit("远程连接请使用 wss")
    path = os.getenv("LLM_CLI_CODEX_PATH", "~/.local/bin/codex")
    dirs = list(filter(None, os.getenv("LUMINE_WORKER_DIRS", "").split(os.pathsep)))
    while True:
        try:
            async with websockets.connect(
                url,
                additional_headers={"Authorization": "Bearer " + token},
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
        await asyncio.sleep(3)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (asyncio.CancelledError, KeyboardInterrupt):
        pass
