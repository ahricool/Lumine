"""Project grants and host-side validation. Never resolve a remote path locally."""

import asyncio
from pathlib import PurePosixPath

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, PositiveInt

from .auth import User
from .console import Admin, audit, guard_admin
from .resources import scrub, visible
from .signals import notify

router = APIRouter(prefix="/api/directories")


class Directory(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host_id: PositiveInt
    path: str = Field(min_length=1, max_length=1024)
    alias: str = Field("", max_length=80)
    agent_ids: list[PositiveInt] = Field(max_length=500)
    users: list[PositiveInt] = Field(default_factory=list, max_length=1000)
    shared: bool = False
    writable: bool = False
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


def capability(host):
    cfg = host["config"]
    if cfg["transport"] != "worker" or cfg["runtime"] != "codex":
        return "项目执行需要 Codex Worker，外部 API 和 SSH 仅支持文本"
    if cfg["archived"] or not cfg["enabled"]:
        return "主机已归档或停用"
    if not host["online"]:
        return "Worker 离线，请检查连接"
    if host["health"].get("projects") is not True:
        return "请升级 Worker 以支持项目会话"
    if not host["health"].get("version"):
        return "请在 Worker 安装并登录 Codex"
    return ""


ONLINE = """coalesce(h.health->>'online'='true' AND h.checked_at>now()-interval '20 seconds'
    AND EXISTS(SELECT FROM worker_links w WHERE w.host_id=h.id AND w.heartbeat>now()-interval '20 seconds'),false)"""


def allowed(db, uid, directory, agent, *, write=False, execute=True):
    """Read current grants, never trust the browser, task snapshot or previous lease."""
    row = db.execute(
        f"""SELECT d.*,h.config,h.health,{ONLINE} online,a.config spec,
        u.id uid,u.role, da.agent_id IS NOT NULL bound
        FROM work_directories d JOIN hosts h ON h.id=d.host_id
        JOIN agents a ON a.id=%s AND a.host_id=h.id
        LEFT JOIN directory_agents da ON da.directory_id=d.id AND da.agent_id=a.id
        JOIN users u ON u.id=%s AND u.enabled WHERE d.id=%s""",
        (agent, uid, directory),
    ).fetchone()
    if not row:
        raise PermissionError
    user = {"id": uid, "role": row["role"]}
    if not all(visible(cfg, user) for cfg in (row, row["config"], row["spec"])):
        raise PermissionError
    if not row["bound"] and row["role"] != "admin":
        raise PermissionError
    spec = row["spec"]
    reason = (
        "目录已归档，请恢复后再使用"
        if row["archived"]
        else "目录已解除 Agent 绑定"
        if not row["bound"]
        else "目录写入权限已撤销"
        if write and not row["writable"]
        else "Agent 已停用或归档"
        if not spec["enabled"] or spec["archived"]
        else row["error"] or capability(row)
    )
    if execute and reason:
        raise ValueError(reason)
    row["reason"] = reason
    return row


def verify(db, uid, req, *, admission=False):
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
    write = req["project_write"]
    if write != (session["writable"] and req["mode"] == "direct"):
        raise PermissionError
    directory = allowed(
        db, uid, session["directory_id"], session["agent_id"], write=write
    )
    if directory["identity"] != req["directory_identity"]:
        raise ValueError("目录身份变化，请核对后新建会话")
    if admission and write:
        # Called under the shared claim lock. Unknown side effects outlive the lease.
        busy = db.execute(
            """SELECT FROM task_runs r WHERE requirements->>'project_write'='true'
            AND requirements->>'directory_id'=%s AND (worker IS NOT NULL OR EXISTS(
                SELECT FROM usage_records u WHERE u.run_id=r.id AND u.state='unknown'))
            LIMIT 1""",
            (str(directory["id"]),),
        ).fetchone()
        if busy is not None:
            raise ValueError("目录写入中或存在待核对的写入，请等待或核对原运行")
    return {
        "path": directory["path"],
        "write": write,
        "identity": directory["identity"],
        "snapshot_only": req["mode"] == "rsi",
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


def check_request(store, uid, host_id, path, write):
    with store.session() as db:
        guard_admin(db, {"uid": uid})
        host = available_host(db, host_id)
        if (not path.startswith("/") or ".." in path.split("/")) and int(
            host["worker_version"].split(".")[1]
        ) < 2:
            raise ValueError("请升级到 Worker 2.2.0 或填写不含 .. 的绝对路径")
        db.execute(
            "DELETE FROM directory_checks WHERE created_at<now()-interval '1 minute'"
        )
        row = db.execute(
            """INSERT INTO directory_checks(session,path,writable)
            SELECT session,%s,%s FROM worker_links WHERE host_id=%s RETURNING id""",
            (path, write, host_id),
        ).fetchone()
        if not row:
            raise ValueError("Worker 离线")
        notify(db, f"host:{host_id}")
        return row["id"]


async def validate_path(store, uid, host_id, path, write):
    key = await asyncio.to_thread(
        check_request, store, uid, host_id, check_path(path, shorthand=True), write
    )

    def read():
        with store.session() as db:
            row = db.execute(
                "SELECT result,session FROM directory_checks WHERE id=%s", (key,)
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
          AND requirements->>'directory_id'=d.id::text AND (%s OR r.owner_id=%s)) running,
        (SELECT json_agg(json_build_object('id',a.id,'config',a.config) ORDER BY a.id)
           FROM directory_agents da JOIN agents a ON da.agent_id=a.id WHERE da.directory_id=d.id) agents
        FROM work_directories d JOIN hosts h ON h.id=d.host_id
        WHERE d.archived=%s AND (%s::int IS NULL OR d.id=%s) ORDER BY d.alias,d.path,d.id""",
        (admin, person["id"], archived, key, key),
    ).fetchall()
    result = []
    for row in rows:
        if not visible(row, person) or not visible(row["config"], person):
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
                "shared",
                "writable",
                "online",
                "running",
            )
        }
        result.append(
            dict(
                data,
                users=row["users"] if admin else [],
                agent_ids=agents,
                reason=row["error"] or capability(row),
            )
        )
    return scrub(result)


@router.get("")
def listing(request: Request, user: User, archived: bool = False):
    with request.app.state.store.session() as db:
        return {"directories": directory_list(db, user, archived)}


def verify_link(db, host_id, result):
    if not db.execute(
        "SELECT 1 FROM worker_links WHERE host_id=%s AND session=%s FOR SHARE",
        (host_id, result["session"]),
    ).fetchone():
        raise ValueError("Worker 连接已变化，请重新校验")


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
        if not body.agent_ids and not body.archived and not old:
            raise ValueError("请选择至少一个 Agent")
        if db.execute(
            "SELECT count(*) n FROM agents WHERE host_id=%s AND id=ANY(%s)",
            (body.host_id, body.agent_ids),
        ).fetchone()["n"] != len(body.agent_ids):
            raise ValueError("请选择同一主机上的 Agent，不能重复绑定")
        if db.execute(
            "SELECT count(*) n FROM users WHERE id=ANY(%s)", (body.users,)
        ).fetchone()["n"] != len(body.users):
            raise ValueError("授权用户不存在或重复")
        if result:
            if result["error"]:
                raise ValueError(result["error"])
            available_host(db, body.host_id)
            verify_link(db, body.host_id, result)
            if old and (old["identity"], old["path"]) != (
                result["identity"],
                result["path"],
            ):
                raise ValueError("目录已变化，不能替换原目录")
        if not old:
            if (
                db.execute(
                    "SELECT FROM work_directories WHERE host_id=%s AND (path=%s OR identity=%s)",
                    (body.host_id, result["path"], result["identity"]),
                ).fetchone()
                is not None
            ):
                raise ValueError("该主机已登记这个目录，请编辑或恢复已有目录")
            key = db.execute(
                """INSERT INTO work_directories(host_id,path,identity)
                VALUES(%s,%s,%s) RETURNING id""",
                (body.host_id, result["path"], result["identity"]),
            ).fetchone()["id"]
        elif body.writable and not old["writable"] and not result:
            raise ValueError("启用写入前请重新校验")
        db.execute(
            """UPDATE work_directories SET alias=%s,users=%s,shared=%s,writable=%s,
                archived=%s,error=CASE WHEN %s THEN '' ELSE error END WHERE id=%s""",
            (
                scrub(body.alias.strip()),
                body.users,
                body.shared,
                body.writable,
                body.archived,
                result is not None,
                key,
            ),
        )
        db.execute("DELETE FROM directory_agents WHERE directory_id=%s", (key,))
        db.execute(
            """INSERT INTO directory_agents(directory_id,host_id,agent_id)
             SELECT %s,%s,unnest(%s::int[])""",
            (key, body.host_id, body.agent_ids),
        )
        audit(
            db,
            user,
            "directories.update" if old else "directories.create",
            key,
            {
                "agents": body.agent_ids,
                "shared": body.shared,
                "users": body.users,
                "write": body.writable,
                "archived": body.archived,
            },
        )
        return directory_list(db, user, body.archived, key)[0]


@router.post("")
async def add(request: Request, user: Admin, body: Directory):
    store = request.app.state.store
    result = await validate_path(
        store, user["uid"], body.host_id, body.path, body.writable
    )
    return await asyncio.to_thread(save_directory, store, user, body, None, result)


@router.post("/{key}")
async def edit(key: int, request: Request, user: Admin, body: Directory):
    store = request.app.state.store

    def upgrading():
        with store.session() as db:
            old = db.execute(
                "SELECT writable FROM work_directories WHERE id=%s", (key,)
            ).fetchone()
            return old and not old["writable"] and body.writable

    result = None
    if await asyncio.to_thread(upgrading):
        result = await validate_path(store, user["uid"], body.host_id, body.path, True)
    return await asyncio.to_thread(save_directory, store, user, body, key, result)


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
    result = await validate_path(
        store, user["uid"], old["host_id"], old["path"], old["writable"]
    )
    error = result["error"]
    if not error and (result["identity"], result["path"]) != (
        old["identity"],
        old["path"],
    ):
        error = "目录身份变化，请核对项目"

    def record():
        with store.session() as db:
            guard_admin(db, user)
            verify_link(db, old["host_id"], result)
            row = db.execute(
                "UPDATE work_directories SET error=%s WHERE id=%s AND writable=%s RETURNING archived",
                (error, key, old["writable"]),
            ).fetchone()
            if not row:
                raise ValueError("授权已变化，请重新校验")
            return directory_list(db, user, row["archived"], key)[0]

    return await asyncio.to_thread(record)
