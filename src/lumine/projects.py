"""Project grants and host-side validation. Never resolve a remote path locally."""

import asyncio
from pathlib import PurePosixPath

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, PositiveInt

from .auth import User
from .console import Admin, audit, guard_admin
from .resources import available_engines, scrub, visible
from .signals import notify

router = APIRouter(prefix="/api/directories")


class Directory(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host_id: PositiveInt
    path: str = Field(min_length=1, max_length=1024)
    alias: str = Field("", max_length=80)
    agent_ids: list[PositiveInt] = Field(max_length=500)
    archived: bool = False


def check_path(path, *, shorthand=False):
    if (
        not isinstance(path, str)
        or not path.strip()
        or path.startswith("//")
        or str(PurePosixPath(path)) == "/"
        or any(ord(c) < 32 for c in path)
        or len(path.encode()) > 2000
        or scrub(path) != path
    ):
        raise ValueError("请填写有效的项目目录，不能使用根目录")
    if not shorthand and (
        not path.startswith("/")
        or ".." in path.split("/")
        or str(PurePosixPath(path)) != path
    ):
        raise ValueError("Worker 未返回规范的绝对目录路径")
    return path


def capability(host, engine=None):
    cfg = host["config"]
    if cfg["transport"] != "worker" or cfg["runtime"] != "codex":
        return "项目执行需要 Worker，外部 API 和 SSH 仅支持文本"
    if cfg["archived"] or not cfg["enabled"]:
        return "主机已归档或停用"
    if not host["online"]:
        return "Worker 离线，请检查连接"
    if host["health"].get("projects") is not True:
        return "请升级 Worker 以支持项目会话"
    engines = available_engines(host["health"])
    if not engines:
        return "请在 Worker 安装 Codex、agy 或 Claude Code"
    if engine and engine not in engines:
        return "该主机当前未检测到所选 CLI"
    return ""


ONLINE = """coalesce(h.health->>'online'='true' AND h.checked_at>now()-interval '20 seconds'
    AND EXISTS(SELECT FROM worker_links w WHERE w.host_id=h.id AND w.heartbeat>now()-interval '20 seconds'),false)"""


def allowed(db, uid, directory, agent, *, lock_host=False):
    """Read current grants, never trust the browser, task snapshot or previous lease."""
    row = db.execute(
        f"""SELECT d.*,h.config,h.health,{ONLINE} online,a.config spec,
        u.id uid,u.role, da.agent_id IS NOT NULL bound
        FROM work_directories d JOIN hosts h ON h.id=d.host_id
        JOIN agents a ON a.id=%s AND a.host_id=h.id
        LEFT JOIN directory_agents da ON da.directory_id=d.id AND da.agent_id=a.id
        JOIN users u ON u.id=%s AND u.enabled WHERE d.id=%s
        {"FOR KEY SHARE OF h" if lock_host else ""}""",
        (agent, uid, directory),
    ).fetchone()
    if not row:
        raise PermissionError
    user = {"id": uid, "role": row["role"]}
    if not all(visible(cfg, user) for cfg in (row["config"], row["spec"])):
        raise PermissionError
    if not row["bound"] and row["role"] != "admin":
        raise PermissionError
    spec = row["spec"]
    reason = (
        "目录已归档，请恢复后再使用"
        if row["archived"]
        else "目录已解除 Agent 绑定"
        if not row["bound"]
        else "Agent 已停用或归档"
        if not spec["enabled"] or spec["archived"]
        else capability(row, spec.get("engine", "codex"))
    )
    if reason:
        raise ValueError(reason)
    row["reason"] = reason
    return row


def legacy_write_busy(db, directory_id):
    """Only legacy Direct tools serialize their read/replace operations."""
    return (
        db.execute(
            """SELECT 1 FROM task_runs r WHERE requirements->>'mode'='direct'
        AND requirements->>'project_write'='true'
        AND requirements->>'directory_id'=%s AND (worker IS NOT NULL OR EXISTS(
        SELECT 1 FROM usage_records u WHERE u.run_id=r.id AND u.state='unknown'))
        LIMIT 1""",
            (str(directory_id),),
        ).fetchone()
        is not None
    )


def verify(db, uid, req, *, admission=False):
    write = req["project_write"]
    if req.get("session_id"):
        session = db.execute(
            """SELECT * FROM chat_sessions WHERE id=%s AND owner_id=%s""",
            (req["session_id"], uid),
        ).fetchone()
        if not session or any(
            session[k] != req[k] for k in ("agent_id", "host_id", "directory_id")
        ):
            raise PermissionError
        if session["archived"]:
            raise ValueError("会话已归档")
        if req["mode"] == "direct" and not write and session["writable"]:
            raise PermissionError
    elif req["mode"] != "rsi":
        raise PermissionError
    if req["mode"] == "rsi" and not write:
        raise ValueError("旧版快照任务需要重新创建并选择工作目录")
    directory = allowed(db, uid, req["directory_id"], req["agent_id"])
    if directory["host_id"] != req["host_id"]:
        raise PermissionError
    if req.get("directory_path") and req["directory_path"] != directory["path"]:
        raise ValueError("工作目录路径已变化")
    if (
        admission
        and write
        and req["mode"] == "direct"
        and legacy_write_busy(db, directory["id"])
    ):
        raise ValueError("目录写入中或存在待核对的写入，请等待或核对原运行")
    return {
        "path": directory["path"],
        "write": write,
        "identity": directory["identity"],
        "auto_edit": directory["auto_edit"] and req["mode"] == "rsi",
    }


def available_host(db, host_id):
    h = db.execute(
        f"""SELECT h.config,h.health,{ONLINE} online,l.version AS worker_version
        FROM hosts h LEFT JOIN worker_links l ON l.host_id=h.id WHERE h.id=%s""",
        (host_id,),
    ).fetchone()
    if not h:
        raise ValueError("主机不存在")
    if reason := capability(h):
        raise ValueError(reason)
    return h


def check_request(store, uid, host_id, path, write, creation=None):
    with store.session() as db:
        guard_admin(db, {"uid": uid})
        host = available_host(db, host_id)
        if creation:
            body, probe = creation
            verify_link(db, host_id, probe)
            check_bindings(db, body, None)
            check_duplicate(db, host_id, path)
        if (not path.startswith("/") or ".." in path.split("/")) and int(
            host["worker_version"].split(".")[1]
        ) < 2:
            raise ValueError("请升级到 Worker 2.2.0 或填写不含 .. 的绝对路径")
        db.execute(
            "DELETE FROM directory_checks WHERE created_at<now()-interval '1 minute'"
        )
        row = db.execute(
            """INSERT INTO directory_checks(session,path,writable,create_missing)
            SELECT session,%s,%s,%s FROM worker_links WHERE host_id=%s RETURNING id""",
            (path, write, bool(creation), host_id),
        ).fetchone()
        if not row:
            raise ValueError("Worker 离线")
        notify(db, f"host:{host_id}")
        return row["id"]


async def validate_path(store, uid, host_id, path, write, *, creation=None):
    key = await asyncio.to_thread(
        check_request,
        store,
        uid,
        host_id,
        check_path(path, shorthand=not creation),
        write,
        creation,
    )

    def read():
        with store.session() as db:
            row = db.execute(
                "SELECT result,connection AS session FROM directory_checks JOIN worker_links USING(session) WHERE id=%s",
                (key,),
            ).fetchone()
            if not row:
                raise ValueError("Worker 连接已变化，请重新校验")
            if row["result"] is not None:
                row["result"]["session"] = row["session"]
                db.execute("DELETE FROM directory_checks WHERE id=%s", (key,))
            return row["result"]

    for _ in range(32):
        result = await asyncio.to_thread(read)
        if result is not None:
            if not result["error"]:
                result["path"] = check_path(result["path"])
            return result
        await store.signals.wait(f"check:{key}", 0.25)
    raise ValueError("Worker 校验超时，请检查连接并重试")


def directory_list(db, user, archived, key=None):
    person = {"role": user["role"], "id": user["uid"]}
    admin = person["role"] == "admin"
    rows = db.execute(
        f"""SELECT d.*,h.config,h.health,{ONLINE} online,
        (SELECT count(*) FROM task_runs r WHERE worker IS NOT NULL
          AND requirements->>'directory_id'=d.id::text AND (%s OR r.owner_id=%s)) + (SELECT count(*) FROM native_permits WHERE directory_id=d.id) running,
        (SELECT json_agg(json_build_object('id',a.id,'config',a.config) ORDER BY a.id)
           FROM directory_agents da JOIN agents a ON da.agent_id=a.id WHERE da.directory_id=d.id) agents
        FROM work_directories d JOIN hosts h ON h.id=d.host_id
        WHERE d.archived=%s AND (%s::int IS NULL OR d.id=%s) ORDER BY d.alias,d.path,d.id""",
        (admin, person["id"], archived, key, key),
    ).fetchall()
    result = []
    for row in rows:
        if not visible(row["config"], person):
            continue
        agents = [a["id"] for a in row["agents"] or [] if visible(a["config"], person)]
        if not agents and not admin:
            continue
        data = {
            k: row[k]
            for k in (
                "id",
                "host_id",
                "alias",
                "path",
                "archived",
                "online",
                "running",
            )
        }
        result.append(
            dict(
                data,
                agent_ids=agents,
                reason=capability(row),
            )
        )
    return scrub(result)


@router.get("")
def listing(request: Request, user: User, archived: bool = False):
    with request.app.state.store.session() as db:
        return {"directories": directory_list(db, user, archived)}


def verify_link(db, host_id, result):
    if not db.execute(
        "SELECT 1 FROM worker_links WHERE host_id=%s AND connection=%s FOR SHARE",
        (host_id, result["session"]),
    ).fetchone():
        raise ValueError("Worker 连接已变化，请重新校验")


def check_bindings(db, body, key):
    if not body.agent_ids and key is None:
        raise ValueError("请选择至少一个 Agent")
    selected = db.execute(
        "SELECT id,config FROM agents WHERE host_id=%s AND id=ANY(%s)",
        (body.host_id, body.agent_ids),
    ).fetchall()
    if len(selected) != len(body.agent_ids):
        raise ValueError("请选择同一主机上的 Agent，不能重复绑定")
    # Allow archiving and unbinding offline. New bindings need a current probe.
    previous = (
        {
            r["agent_id"]
            for r in db.execute(
                "SELECT agent_id FROM directory_agents WHERE directory_id=%s",
                (key,),
            )
        }
        if key is not None
        else set()
    )
    added = [a["config"] for a in selected if a["id"] not in previous]
    if added:
        engines = available_engines(available_host(db, body.host_id)["health"])
        if any(
            not a["enabled"] or a["archived"] or a.get("engine", "codex") not in engines
            for a in added
        ):
            raise ValueError("所选 CLI 已不可用，请刷新主机后重新选择")


def check_duplicate(db, host_id, path):
    if db.execute(
        "SELECT 1 FROM work_directories WHERE host_id=%s AND path=%s",
        (host_id, path),
    ).fetchone():
        raise ValueError("该主机已登记这个目录，请编辑或恢复已有目录")


def save_directory(store, user, body, key, result):
    with store.session() as db:
        guard_admin(db, user)
        old = None
        if key is not None:
            old = db.execute(
                "SELECT * FROM work_directories WHERE id=%s FOR UPDATE", (key,)
            ).fetchone()
            if not old or (old["host_id"], old["path"]) != (body.host_id, body.path):
                raise ValueError("不能更改主机或目录路径，请新增目录")
        check_bindings(db, body, key)
        if result:
            if result["error"]:
                raise ValueError(result["error"])
            verify_link(db, body.host_id, result)
        if not old:
            check_duplicate(db, body.host_id, result["path"])
            key = db.execute(
                """INSERT INTO work_directories(host_id,path,identity,auto_edit)
                VALUES(%s,%s,%s,%s) RETURNING id""",
                (
                    body.host_id,
                    result["path"],
                    result["identity"],
                    result.get("empty", False),
                ),
            ).fetchone()["id"]
        db.execute(
            """UPDATE work_directories SET alias=%s,shared=true,users='{}',writable=true,
                archived=%s WHERE id=%s""",
            (scrub(body.alias.strip()), body.archived, key),
        )
        # Preserve the cache for bindings retained during an alias edit.
        db.execute(
            "DELETE FROM directory_agents WHERE directory_id=%s AND NOT (agent_id=ANY(%s::int[]))",
            (key, body.agent_ids),
        )
        db.execute(
            """INSERT INTO directory_agents(directory_id,host_id,agent_id)
             SELECT %s,%s,unnest(%s::int[]) ON CONFLICT DO NOTHING""",
            (key, body.host_id, body.agent_ids),
        )
        audit(
            db,
            user,
            "directories.update" if old else "directories.create",
            key,
            {
                "agents": body.agent_ids,
                "archived": body.archived,
            },
        )
        return directory_list(db, user, body.archived, key)[0]


@router.post("")
async def add(request: Request, user: Admin, body: Directory):
    store = request.app.state.store
    result = await validate_path(store, user["uid"], body.host_id, body.path, True)
    if missing := result.get("missing"):
        result = await validate_path(
            store, user["uid"], body.host_id, missing, True, creation=(body, result)
        )
    return await asyncio.to_thread(save_directory, store, user, body, None, result)


@router.post("/{key}")
async def edit(key: int, request: Request, user: Admin, body: Directory):
    store = request.app.state.store

    return await asyncio.to_thread(save_directory, store, user, body, key, None)


@router.post("/{key}/validate")
async def recheck(key: int, request: Request, user: Admin):
    store = request.app.state.store

    def load():
        with store.session() as db:
            row = db.execute(
                "SELECT * FROM work_directories WHERE id=%s", (key,)
            ).fetchone()
            if not row:
                raise ValueError("目录不存在")
            return row

    old = await asyncio.to_thread(load)
    result = await validate_path(store, user["uid"], old["host_id"], old["path"], True)

    # A failed probe is transient, e.g. an unmounted drive. Never block later calls.
    def checked():
        with store.session() as db:
            guard_admin(db, user)
            verify_link(db, old["host_id"], result)
            if result["error"]:
                raise ValueError(result["error"])
            if result["path"] != old["path"]:
                raise ValueError("工作目录路径已变化")
            current = directory_list(db, user, old["archived"], key)
            if not current:
                raise ValueError("目录状态已变化，请刷新")
            return current[0]

    return await asyncio.to_thread(checked)
