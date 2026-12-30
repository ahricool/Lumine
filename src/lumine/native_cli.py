"""Read Agent-owned histories on the Worker. Never accept a client path or CLI flags."""

import asyncio
import fcntl
import hashlib
import json
import os
import platform
import re
import sqlite3
import struct
import sys
import tempfile
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

if __package__:
    from . import cli_turn, native_turn, project_codex, slash
    from .project_tools import Project, ProjectError, terminate
else:
    import cli_turn
    import native_turn
    import project_codex
    import slash
    from project_tools import Project, ProjectError, terminate


def stamp(seconds):
    return datetime.fromtimestamp(seconds, UTC).isoformat()


def utc_time(value):
    parsed = datetime.fromisoformat(value)
    return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def aliases(root):
    paths = [root]
    if sys.platform == "darwin" and root.startswith(("/private/var/", "/private/tmp/")):
        paths.append(root[8:])
    return paths


def session(key, title, updated, busy=False, revision=""):
    if (
        not isinstance(key, str)
        or not re.fullmatch("[0-9a-f-]{36}", key)
        or str(UUID(key)) != key
    ):
        raise ProjectError("原生会话 ID 无效")
    title = " ".join(clean(title or "").split())
    return {
        "thread": key,
        "title": title[:100] or "未命名会话",
        "updated_at": updated,
        "state": "running" if busy else "completed",
        "revision": str(revision),
    }


def clean(text):
    # Stream CLI tool protocol is part of the native transcript, not a chat message.
    if (
        text.startswith("The project is remote. Do not use native tools.")
        and "\n\n" in text
    ):
        return text.split("\n\n", 1)[1]
    if text.startswith('{"worker_result":') or re.match(
        r"\s*LUMINE_[0-9a-f]{16} ", text
    ):
        return ""
    return text


def message(role, text, at=None):
    return {"role": role, "content": clean(text), "created_at": at}


def codex_time(item, turn):
    user = item["type"] == "userMessage"
    fields = (
        ("startedAtMs", "completedAtMs") if user else ("completedAtMs", "startedAtMs")
    )
    for name in fields:
        value = item.get(name)
        if isinstance(value, (int, float)):
            try:
                return stamp(value / 1000)
            except (OverflowError, ValueError, OSError):
                continue
    # Older app-servers only timestamp the whole turn, in seconds.
    boundary = turn.get("startedAt" if user else "completedAt")
    if isinstance(boundary, (int, float)):
        try:
            return stamp(boundary)
        except (OverflowError, ValueError, OSError):
            return None


def claude_active(config, root):
    active = set()
    for path in (config / "sessions").glob("*.json"):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            info = json.loads(path.read_bytes())
            if (
                info["cwd"] in aliases(root)
                and info["status"] != "idle"
                and int(info["pid"]) > 0
            ):
                os.kill(int(info["pid"]), 0)
                active.add(info["sessionId"])
        except (OSError, KeyError, ValueError, TypeError, OverflowError):
            continue
    return active


def claude(root, key=None):
    projects = (
        Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
        / "projects"
    )
    result = []
    if not projects.is_dir():
        return result
    active = claude_active(projects.parent, root)
    for folder in projects.iterdir():
        if folder.is_symlink() or not folder.is_dir():
            continue
        # Claude shortens long slugs and may append a hash. The recorded cwd is authoritative.
        if not any(
            folder.name.startswith(re.sub("[^a-zA-Z0-9]", "-", x)[:180])
            for x in aliases(root)
        ):
            continue
        for path in folder.glob((key or "*") + ".jsonl"):
            if (
                path.is_symlink()
                or not path.is_file()
                or not re.fullmatch("[0-9a-f-]{36}", path.stem)
            ):
                continue
            stat = path.stat()
            msgs = []
            latest = None
            title = ""
            with path.open("rb") as f:
                for line in f:
                    try:
                        r = json.loads(line)
                    except (ValueError, UnicodeError):
                        continue
                    if not isinstance(r, dict):
                        continue
                    if r.get("type") == "custom-title":
                        title = r.get("customTitle") or title
                    if (
                        r.get("type") not in ("user", "assistant")
                        or r.get("isMeta")
                        or r.get("isSidechain")
                    ):
                        continue
                    if r.get("sessionId") != path.stem or r.get("cwd") not in aliases(
                        root
                    ):
                        msgs = []
                        break
                    text = r.get("message", {}).get("content", "")
                    if isinstance(text, list):
                        text = "\n".join(
                            x["text"] for x in text if x.get("type") == "text"
                        )
                    if isinstance(text, str) and text:
                        # Claude emits its own compaction summary and terminal
                        # markup as synthetic user rows. They are not prompts.
                        if r.get("isCompactSummary") or (
                            r["type"] == "user"
                            and not r.get("promptSource")
                            and text.startswith(
                                (
                                    "<command-name>/compact</command-name>",
                                    "<local-command-stdout>Compacted ",
                                )
                            )
                        ):
                            continue
                        m = message(r["type"], text, r.get("timestamp"))
                        if not m["content"].strip():
                            continue
                        if key or not msgs:
                            msgs.append(m)
                        # Metadata writes change the revision even on long-idle threads.
                        try:
                            at = utc_time(m["created_at"])
                        except (TypeError, ValueError, OverflowError):
                            continue
                        if latest is None or at > latest:
                            latest = at
            if not msgs:
                continue
            row = session(
                path.stem,
                title or msgs[0]["content"],
                latest.isoformat() if latest else stamp(stat.st_mtime),
                busy=path.stem in active,
                revision=f"{stat.st_mtime_ns}-{stat.st_size}",
            )
            if key:
                row["messages"] = msgs
            result.append(row)
    return result


def agy_session_open(home, key):
    """Check the per-conversation SQLite WAL database without acquiring a lock."""
    # ACP sessions may have no presence file. An open WAL connection holds
    # a POSIX shared lock on the main DB even between statements. F_GETLK
    # queries conflicting locks only. Never test by locking out the CLI.
    if sys.platform == "darwin":
        fmt = "qqihh"  # start, length, pid, type, whence
        fields = (0, 0, 0, fcntl.F_WRLCK, os.SEEK_SET)
        kind = 3
    elif (
        sys.platform == "linux"
        and platform.machine() in ("x86_64", "aarch64")
        and sys.maxsize > 2**32
    ):
        fmt = "hhqqi4x"  # type, whence, start, length, pid
        fields = (fcntl.F_WRLCK, os.SEEK_SET, 0, 0, 0)
        kind = 0
    else:
        return None
    path = home / "conversations" / f"{key}.db"
    try:
        if path.is_symlink() or not path.is_file():
            return None
        with path.open("rb") as db:
            header = db.read(20)
            if not header.startswith(b"SQLite format 3\0") or header[18:] != b"\2\2":
                return None
            reply = fcntl.fcntl(db, fcntl.F_GETLK, struct.pack(fmt, *fields))
            return struct.unpack(fmt, reply)[kind] != fcntl.F_UNLCK
    except OSError:
        return None


def agy_index(root):
    path = Path.home() / ".gemini/antigravity-cli/conversation_summaries.db"
    if not path.is_file():
        return []
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)
    try:
        rows = db.execute("""SELECT conversation_id,title,preview,last_modified_time,workspace_uris,status,step_count
            FROM conversation_summaries WHERE nesting_depth=0 AND parent_conversation_id=''""")
        uris = {Path(x).as_uri() for x in aliases(root)}
        result = []
        for key, title, preview, updated, dirs, status, steps in rows:
            try:
                paths = json.loads(dirs)
            except ValueError:
                continue
            if not isinstance(paths, list) or len(paths) != 1 or paths[0] not in uris:
                continue
            row = session(
                key,
                title or preview,
                utc_time(updated).isoformat(),
                status.endswith(("RUNNING", "BUSY", "WAITING_FOR_USER")),
                f"v2-{updated}-{steps}-{status}",
            )
            if (
                row["state"] == "running"
                and agy_session_open(path.parent, key) is False
            ):
                row["state"] = "interrupted"
            result.append(row)
        return result
    finally:
        db.close()


# A history-only ACP process also holds a SQLite lock. Wait for that read
# before deciding if an external session owns the lock, including on send.
_agy_reads: dict[str, asyncio.Event] = {}


async def agy_rows(root, key):
    while True:
        pending = _agy_reads.copy()
        rows = await asyncio.to_thread(agy_index, root)
        # A reader may have exited between the probe and this coroutine resuming.
        pending.update(_agy_reads)
        for row in rows:
            thread = row["thread"]
            if thread in pending and (
                thread == key or (not key and row["state"] == "running")
            ):
                await pending[thread].wait()
                break
        else:
            return rows


async def agy_load(cli, root, key, work):
    proc = await project_codex.spawn(
        native_turn.command("agy", cli, None),
        work,
    )
    messages = []

    async def rpc(n, method, **params):
        proc.stdin.write(
            (
                json.dumps(
                    {"jsonrpc": "2.0", "id": n, "method": method, "params": params}
                )
                + "\n"
            ).encode()
        )
        await proc.stdin.drain()
        while True:
            r = json.loads(await proc.stdout.readline())
            if r.get("id") == n and not r.get("method"):
                if "error" in r:
                    raise ProjectError("agy 无法读取会话，请检查版本及登录")
                return r["result"]
            if r.get("method") != "session/update":
                continue
            if r["params"]["sessionId"] != key:
                raise ProjectError("agy 返回了其他会话")
            up = r["params"]["update"]
            role = {
                "user_message_chunk": "user",
                "agent_message_chunk": "assistant",
            }.get(up["sessionUpdate"])
            if role and up["content"]["type"] == "text":
                at = up.get("timestamp") or r["params"].get("timestamp")
                messages.append(
                    message(
                        role, up["content"]["text"], at if isinstance(at, str) else None
                    )
                )

    try:
        await rpc(1, "initialize", protocolVersion=1, clientCapabilities={})
        for i, cwd in enumerate(aliases(root)):
            found = await rpc(i + 2, "session/list", cwd=cwd)
            if any(
                s["sessionId"] == key and s["cwd"] == cwd for s in found["sessions"]
            ):
                await rpc(4, "session/load", sessionId=key, cwd=cwd, mcpServers=[])
                return messages
        raise ProjectError("agy 会话不属于此目录")
    finally:
        await terminate(proc)


CODEX_TURN_STATES = {
    "inProgress": "running",
    "completed": "completed",
    "failed": "failed",
    "interrupted": "interrupted",
}


def codex_home():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def codex_writer_alive(key):
    # A killed CLI can leave both an inProgress row and an unlocked file.
    locks = codex_home() / "thread-writer-locks"
    if not locks.is_dir():
        return None
    try:
        with (locks / f"{key}.lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return False
    except BlockingIOError:
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return None


def codex_states(keys):
    # A fresh app-server reports other processes' threads as notLoaded and
    # synthesizes interrupted for their unfinished turns. Only query IDs
    # already returned by the cwd-scoped thread/list, never load their items.
    index = (
        Path(os.environ.get("CODEX_SQLITE_HOME") or codex_home())
        / "thread_history_1.sqlite"
    )
    if not keys or not index.is_absolute() or not index.is_file():
        return {}
    states = {}
    try:
        with closing(
            sqlite3.connect(index.as_uri() + "?mode=ro", uri=True, timeout=0.2)
        ) as db:
            for key in keys:
                latest = db.execute(
                    "SELECT status FROM thread_turns WHERE thread_id=? "
                    "ORDER BY rollout_ordinal DESC LIMIT 1",
                    (key,),
                ).fetchone()
                if latest and (state := CODEX_TURN_STATES.get(latest[0])):
                    if state == "running" and codex_writer_alive(key) is False:
                        state = "interrupted"
                    states[key] = state
    except sqlite3.Error:
        # Older CLIs and incompatible or busy indexes still support RPC reads.
        return {}
    return states


def legacy_codex_thread(thread):
    """Only migrate threads created with Lumine's old fixed instructions and tools."""
    path = Path(thread.get("path") or "")
    try:
        if not rollout_revision(thread):
            return False
        with path.open("rb") as source:
            record = json.loads(source.readline(262144))
        meta = record["payload"]
        return (
            record["type"] == "session_meta"
            and meta["id"] == thread["id"]
            and meta["originator"] == "lumine"
            and meta["base_instructions"]["text"]
            == "You are a coding assistant. Answer in the user's language."
            and any(tool["name"] == "list_files" for tool in meta["dynamic_tools"])
        )
    except (OSError, ValueError, KeyError, TypeError):
        return False


def rollout_revision(thread):
    # Avoid asking for every turn on every poll. updatedAt alone has second precision.
    path = Path(thread.get("path") or "")
    root = codex_home() / "sessions"
    try:
        if (
            path.is_absolute()
            and path.resolve().is_relative_to(root.resolve())
            and path.is_file()
        ):
            info = path.stat()
            # Invalidate cached transcripts created before item times were read.
            return f"v2-{info.st_ino}-{info.st_size}-{info.st_mtime_ns}"
    except OSError:
        pass
    return ""


async def codex(request, key, work):
    turn = project_codex.Transport(request, None)
    turn.proc = await project_codex.spawn(
        native_turn.command("codex", request["path"], None), work
    )
    try:
        await turn.request_rpc(
            1, "initialize", {"clientInfo": {"name": "lumine", "version": "2.15.0"}}
        )
        await turn.send(method="initialized")
        cursor = None
        result = []
        paths = aliases(turn.project.root)
        while True:
            page = await turn.request_rpc(
                2,
                "thread/list",
                {
                    "cwd": paths if len(paths) > 1 else paths[0],
                    "sourceKinds": ["cli", "vscode", "exec", "appServer"],
                    "modelProviders": [],
                    "sortKey": "updated_at",
                    "limit": 100,
                    "cursor": cursor,
                    "useStateDbOnly": True,
                },
            )
            for t in page["data"]:
                if t["cwd"] not in paths or (key and t["id"] != key):
                    continue
                row = session(
                    t["id"],
                    t.get("name") or t.get("preview"),
                    stamp(t["updatedAt"]),
                )
                row["state"] = {
                    "active": "running",
                    "idle": "completed",
                    "systemError": "failed",
                }.get(t.get("status", {}).get("type"), "unknown")
                if key:
                    row["revision"] = rollout_revision(t)
                    if request["op"] == "send":
                        request["legacy_codex"] = legacy_codex_thread(t)
                result.append(row)
            cursor = page.get("nextCursor")
            if not cursor or (key and result):
                break
        states = await asyncio.to_thread(codex_states, [r["thread"] for r in result])
        for row in result:
            if row["state"] != "running" and row["thread"] in states:
                row["state"] = states[row["thread"]]
        if key and result:
            row = result[0]
            # Even if the rollout file is unchanged, RPC can report a newly
            # started turn before the read-only history index has caught up.
            status_only = request["op"] == "send" or (
                not request.get("before")
                and row["revision"]
                and row["revision"] == request.get("revision")
            )
            messages = []
            cursor = None
            while True:
                page = await turn.request_rpc(
                    3,
                    "thread/turns/list",
                    {
                        "threadId": key,
                        "cursor": cursor,
                        "limit": 1 if status_only else 15,
                        "itemsView": "notLoaded" if status_only else "full",
                        "sortDirection": "desc",
                    },
                )
                if not cursor and page["data"]:
                    first = page["data"][0]
                    latest = CODEX_TURN_STATES.get(first.get("status"))
                    if latest == "running":
                        row["state"] = "running"
                    elif latest and key not in states and row["state"] != "running":
                        # Without the index an unfinished external turn can be
                        # indistinguishable from an interruption in this RPC.
                        if latest == "interrupted" and first.get("completedAt") is None:
                            row["state"] = "unknown"
                        else:
                            row["state"] = latest
                if status_only:
                    return result
                chunk = []
                for t in reversed(page["data"]):
                    for item in t["items"]:
                        if item["type"] == "userMessage":
                            chunk.append(
                                message(
                                    "user",
                                    "\n".join(
                                        x["text"]
                                        for x in item["content"]
                                        if x["type"] == "text"
                                    ),
                                    codex_time(item, t),
                                )
                            )
                        elif item["type"] == "agentMessage":
                            chunk.append(
                                message("assistant", item["text"], codex_time(item, t))
                            )
                messages = chunk + messages
                cursor = page.get("nextCursor")
                if not cursor:
                    break
            result[0]["messages"] = messages
        return result
    finally:
        await terminate(turn.proc)


async def history(request, work, executing=None):
    engine = request["engine"]
    key = request.get("thread")
    if key and str(UUID(key)) != key:
        raise ProjectError("原生会话 ID 无效")
    root = request["project"]["path"]
    if engine == "claude":
        rows = await asyncio.to_thread(claude, root, key)
    elif engine == "agy":
        rows = await agy_rows(root, key)
    elif engine == "codex":
        rows = await codex(request, key, work)
    else:
        raise ProjectError("未知 CLI")
    if executing:
        running = {
            active.get("thread") or active.get("native_id")
            for active in executing.values()
            if active["directory_id"] == request["directory_id"]
            and active["engine"] == engine
        }
        for row in rows:
            if row["thread"] in running:
                row["state"] = "running"
    if not key:
        return {"sessions": sorted(rows, key=lambda r: r["updated_at"], reverse=True)}
    found = [r for r in rows if r["thread"] == key]
    if len(found) != 1:
        raise ProjectError("原生会话不存在或不属于当前目录")
    row = found[0]
    if row["state"] == "running":
        if request["op"] == "send":
            raise ProjectError("原生会话正在执行，请稍后重试")
        if engine == "agy":
            # ACP history was not loaded. The CLI may already have persisted
            # its final idle revision while the Worker is awaiting process exit.
            row["revision"] = ""
            return {"session": row, "unchanged": True}
    if request["op"] == "send":
        return {}
    before = request.get("before")
    if not before and row["revision"] and row["revision"] == request.get("revision"):
        row.pop("messages", None)
        return {"session": row, "unchanged": True}
    if engine == "agy":
        _agy_reads[key] = asyncio.Event()
        try:
            row["messages"] = await agy_load(request["path"], root, key, work)
        finally:
            _agy_reads.pop(key).set()
    messages = [m for m in row.pop("messages") if m["content"]]
    if not row["revision"]:
        row["revision"] = hashlib.sha256(json.dumps(messages).encode()).hexdigest()
        if not before and row["revision"] == request.get("revision"):
            return {"session": row, "unchanged": True}
    end = min(len(messages), before - 1 if before else len(messages))
    page = []
    size = 0
    for i in range(end - 1, max(-1, end - 51), -1):
        m = messages[i]
        m["id"] = i + 1
        if len(m["content"]) > 180000:
            m["content"] = m["content"][:180000] + "\n[显示已截断]"
        size += len(m["content"])
        if size > 200000 and page:
            break
        page.append(m)
    return {
        "session": row,
        "more": bool(page and page[-1]["id"] > 1),
        "messages": page[::-1],
    }


async def perform(msg, path, stop, emit, executing):
    engine = msg["engine"]
    if engine not in ("agy", "claude", "codex"):
        raise ProjectError("未知 CLI")
    request = dict(msg, path=cli_turn.binary(engine, path), native=True)
    if request["op"] == "models":
        turn = native_turn.NativeTurn(request, None)
        await project_codex.run_turn(turn, stop)
        if not turn.models:
            raise ProjectError("未取得模型列表，请检查主机 CLI 版本和登录状态")
        return {"models": turn.models}
    if request["op"] == "send":
        try:
            request["slash"] = slash.parse(
                engine, request["content"], request.get("thread")
            )
        except ValueError as exc:
            raise ProjectError(str(exc)) from exc
    if request["op"] != "send" or request.get("thread"):
        with (
            Project(request["project"]) as project,
            tempfile.TemporaryDirectory() as work,
        ):
            result = await history(request, work, executing)
            project.check()
            if request["op"] != "send":
                return result
    if stop.is_set():
        raise project_codex.Stopped
    # The CLI assigns a new thread after launch. The request ID is stable throughout.
    target = msg["client_id"]
    executing[target] = request
    try:
        if request["slash"] == "/help":
            return {
                "output": "\n".join(
                    f"{k}　{v}" for k, v in slash.COMMANDS[engine].items()
                )
            }
        output = await native_turn.execute(request, emit, stop)
        if request["slash"]:
            return {"output": output}
    finally:
        executing.pop(target, None)
    key = request.get("native_id")
    if (
        not key
        or str(UUID(key)) != key
        or (request.get("thread") and request["thread"] != key)
    ):
        raise project_codex.Unconfirmed
    return {"thread": key}
