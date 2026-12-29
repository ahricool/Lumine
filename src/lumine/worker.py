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

VERSION = "2.14.0"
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


class Supervisor:
    """One per process. Only the writer and ephemeral reads belong to a socket."""

    def __init__(self, path, dirs):
        self.path = path
        self.dirs = dirs
        self.jobs = {}
        self.executing = {}
        self.questions = {}
        self.readers = asyncio.Semaphore(4)
        self.outbox = {}
        self.queue = None
        self.receipts = True

    def publish(self, packet, key=None):
        # Keep startup, outstanding questions and final receipts until resolved.
        # Never block the CLI on network backpressure or retain a transcript.
        if key is not None:
            self.outbox[key] = packet
        if self.queue is not None and (key is not None or self.queue.qsize() < 128):
            self.queue.put_nowait((key, packet))

    def complete(self, key, packet):
        self.outbox.pop((key, "start"), None)
        self.publish(packet, (key, "end"))

    async def write(self, ws, queue, ready):
        await ready.wait()
        while True:
            key, packet = await queue.get()
            if (
                key is not None
                and key[1] != "start"
                and self.outbox.get(key) is not packet
            ):
                continue
            await ws.send(json.dumps(packet, ensure_ascii=False))
            if not self.receipts and key and key[1] == "end":
                self.outbox.pop(key, None)

    async def shutdown(self):
        pending = list(self.jobs.values())
        for _, stop, _ in pending:
            stop.set()
        await asyncio.gather(*(task for _, _, task in pending), return_exceptions=True)

    async def query(self, client, prompt, deliver):
        token = secrets.token_hex(16)
        key = (client, token)
        future = self.questions[key] = asyncio.get_running_loop().create_future()
        try:
            await deliver({"prompt": dict(prompt, token=token)})
            return await future
        finally:
            self.questions.pop(key, None)
            self.outbox.pop(key, None)

    async def call(self, msg, ids, stop):
        result = {}
        self.publish({"type": "started", **ids}, (ids["id"], "start"))
        try:
            body = msg["payload"]
            directory = body.get("directory")
            if directory and directory not in self.dirs:
                raise ValueError
            request = {
                "path": self.path,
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
                    self.publish(
                        {"type": "question", **ids, **data},
                        (ids["id"], data["prompt"]["token"]),
                    )

                async def ask(prompt):
                    return await self.query(ids["id"], prompt, question)

                request.update(
                    engine=engine,
                    path=cli_turn.binary(engine, self.path),
                    project=target,
                    content=request["prompt"],
                    native_rsi=True,
                    ask=ask,
                )
                output = await native_turn.execute(request, None, stop)
            elif target is not None:
                raise project_tools.ProjectError("仅原生会话和 RSI 支持指定工作目录")
            elif engine == "codex":
                output = await invoke("codex_host.py", request, stop)
            else:
                request.update(engine=engine, path=cli_turn.binary(engine, self.path))
                output = await cli_turn.execute(request, stop)
            result = {"type": "result", "output": output}
        except (UnknownExit, project_codex.Unconfirmed, json.JSONDecodeError):
            result = {"type": "unknown"}
        except project_tools.ProjectError as exc:
            result = {"type": "failed", "error": str(exc)}
        except (Cancelled, project_codex.Stopped):
            result = {"type": "cancelled"}
        except (OSError, ValueError, TypeError, KeyError):
            result = {"type": "unknown" if stop.is_set() else "failed"}
        self.complete(ids["id"], {**result, **ids})

    async def native(self, msg, stop, socket=None):
        async def reply(data):
            packet = {"type": "native_reply", "id": msg["id"], "data": data}
            if socket is not None:
                await socket.send(json.dumps(packet, ensure_ascii=False))
                return
            client = msg["client_id"]
            packet["client_id"] = client
            if "prompt" in data:
                self.publish(packet, (client, data["prompt"]["token"]))
            elif data.get("kind") == "ready":
                self.publish(packet, (client, "start"))
            elif "delta" in data:
                self.publish(packet)
            else:
                self.complete(client, packet)

        async def emit(kind, text, **position):
            if kind != "ready":
                msg["preview"].append(kind, text, **position)
            await reply({"delta": text, "kind": kind, **position})

        async def ask(prompt):
            return await self.query(msg["client_id"], prompt, reply)

        try:
            timeout = msg["timeout"]
            async with asyncio.timeout(None if timeout is None else timeout + 5):
                if msg["op"] in ("steer", "preview"):
                    active = self.executing.get(msg["client_id"])
                    if (
                        not active
                        or active["directory_id"] != msg["directory_id"]
                        or active["agent_id"] != msg["agent_id"]
                        or active["engine"] != msg["engine"]
                        or active["project"]["path"] != msg["project"]["path"]
                        or (msg["op"] == "steer" and "steer" not in active)
                        or (
                            msg.get("thread")
                            and msg["thread"]
                            != (active.get("native_id") or active.get("thread"))
                        )
                    ):
                        raise project_tools.ProjectError("本轮已结束或会话已变化")
                    if msg["op"] == "preview":
                        data = active["preview"].snapshot(
                            msg.get("known"), "steer" in active
                        )
                    else:
                        await active["steer"](msg["message_id"], msg["content"])
                        # The originating stream cannot position another page's
                        # input. Switch it to the same Worker view as its peers.
                        if msg.get("thread"):
                            await active["share"]()
                        data = {"accepted": True}
                elif msg["op"] == "send":
                    msg["share"] = lambda: reply({"kind": "shared", "delta": ""})
                    msg["preview"] = native_turn.TurnPreview(msg)
                    msg["ask"] = ask
                    data = await native_cli.perform(
                        msg, self.path, stop, emit, self.executing
                    )
                else:
                    async with self.readers:
                        data = await native_cli.perform(
                            msg, self.path, stop, emit, self.executing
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

    def track(self, key, ids, stop, task):
        self.jobs[key] = (ids, stop, task)

        def finished(task):
            self.jobs.pop(key, None)
            if not task.cancelled():
                task.exception()

        task.add_done_callback(finished)


async def serve(ws, path, dirs, supervisor=None):
    pool = supervisor or Supervisor(path, dirs)
    jobs = pool.jobs
    questions = pool.questions
    ready = asyncio.Event()
    refresh = asyncio.Event()
    queue = pool.queue = asyncio.Queue()
    for item in pool.outbox.items():
        queue.put_nowait(item)
    reads = set()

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
            if not ready.is_set():
                data["managed"] = list(
                    {key for key in jobs if isinstance(key, str)}
                    | {
                        key
                        for key, kind in pool.outbox
                        if isinstance(key, str) and kind == "end"
                    }
                )
            pong = await ws.ping()
            data["latency"] = round(await asyncio.wait_for(pong, 5) * 1000)
            await ws.send(json.dumps({"type": "health", "data": data}))
            ready.set()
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
            if msg["type"] == "receipt":
                pool.outbox.pop((key, "end"), None)
                continue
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
                    if key not in jobs and (key, "end") not in pool.outbox:
                        stop = asyncio.Event()
                        pool.track(
                            key, {}, stop, asyncio.create_task(pool.native(msg, stop))
                        )
                else:
                    task = asyncio.create_task(pool.native(msg, asyncio.Event(), ws))
                    reads.add(task)
                    task.add_done_callback(reads.discard)
                    task.add_done_callback(
                        lambda t: None if t.cancelled() else t.exception()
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
                            probe=True,
                            create_missing=msg.get("create_missing") is True,
                        )
                    )
                except project_tools.MissingDirectory as exc:
                    reply.update(error=str(exc), missing=exc.path)
                except project_tools.ProjectError as exc:
                    reply["error"] = str(exc)
                await ws.send(json.dumps(reply))
                continue
            ids = {k: msg[k] for k in ("id", "run_id", "epoch", "call_id")}
            if msg["type"] == "cancel" and key in jobs and ids == jobs[key][0]:
                jobs[key][1].set()
            elif (
                msg["type"] == "call"
                and key not in jobs
                and (key, "end") not in pool.outbox
            ):
                stop = asyncio.Event()
                task = asyncio.create_task(pool.call(msg, ids, stop))
                pool.track(key, ids, stop, task)

    loops = [
        asyncio.create_task(coro)
        for coro in (heartbeat(), listen(), pool.write(ws, queue, ready))
    ]
    try:
        done, _ = await asyncio.wait(loops, return_when=asyncio.FIRST_COMPLETED)
        for j in done:
            if exc := j.exception():
                print("连接结束", type(exc).__name__, flush=True)
    finally:
        pool.queue = None
        pending = [*loops, *reads]
        for j in pending:
            j.cancel()
        await asyncio.gather(*pending, return_exceptions=True)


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
    supervisor = Supervisor(path, dirs)
    try:
        await reconnect(supervisor, url, token, config.get("revision", ""))
    finally:
        await supervisor.shutdown()


async def reconnect(supervisor, url, token, revision):
    instance = secrets.token_hex(32)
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
                    "X-Lumine-Revision": revision,
                    "X-Lumine-Instance": instance,
                },
                max_size=4 * 1024**2,
                ping_timeout=15,
            ) as ws:
                supervisor.receipts = (
                    ws.response.headers.get("x-lumine-supervision") == "1"
                )
                print("Worker 已连接", flush=True)
                await serve(ws, supervisor.path, supervisor.dirs, supervisor)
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
