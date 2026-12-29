"""Only explicit admin requests enqueue work. Version checks never enqueue SSH."""

import asyncio
import base64
import hashlib
import json
import os
import re
import secrets
import shlex
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

import asyncssh
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from cryptography.fernet import Fernet, InvalidToken
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from .resources import Host
from .worker import VERSION

REPOSITORY = "https://github.com/ahricool/Lumine.git"
BUSY = ("queued", "deploying", "connecting", "uninstall_queued", "uninstalling")


def revision():
    value = os.getenv("LUMINE_REVISION")
    if not value:
        try:
            value = subprocess.check_output(
                ["git", "rev-parse", "HEAD"],
                cwd=Path(__file__).resolve().parent,
                stderr=subprocess.DEVNULL,
                text=True,
            ).strip()
        except (OSError, subprocess.CalledProcessError):
            return ""
    return value if re.fullmatch("[0-9a-f]{40}", value) else ""


REVISION = revision()


class Target(BaseModel):
    address: str = Field(min_length=1, max_length=255, pattern=r"^[a-zA-Z0-9:._-]+$")
    port: int = Field(22, ge=1, le=65535)


class Deployment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field("root", pattern=r"^[a-zA-Z_][a-zA-Z0-9_.-]{0,63}$")
    password: SecretStr | None = Field(None, max_length=4096)
    host_key: str = Field(max_length=8192)
    origin: str = Field(max_length=512)
    codex_path: str = Field(
        "~/.local/bin/codex", max_length=512, pattern=r"^(~/|/)[^\x00\r\n]+$"
    )


class HostInput(Host):
    reference: str = Field(
        default_factory=lambda: "W" + secrets.token_hex(10).upper(),
        pattern=r"^[A-Z][A-Z0-9_]{0,31}$",
    )
    deployment: Deployment | None = Field(None, exclude=True)


async def inspect_key(target):
    try:
        async with asyncio.timeout(10):
            key = await asyncssh.get_server_host_key(
                target.address, target.port, config=None
            )
        if key:
            return {
                "host_key": key.export_public_key().decode().strip(),
                "fingerprint": key.get_fingerprint(),
            }
    except (OSError, asyncssh.Error, ValueError):
        pass
    raise ValueError("无法读取 SSH 公钥，请检查地址和端口")


def cipher():
    key = os.getenv("LUMINE_DEPLOY_KEY") or os.getenv("SECRET_KEY", "")
    if len(key.encode()) < 32:
        raise ValueError(
            "请在服务端设置至少 32 字节的固定 LUMINE_DEPLOY_KEY 或 SECRET_KEY"
        )
    return Fernet(
        base64.urlsafe_b64encode(
            hashlib.sha256(b"lumine-worker-v1\0" + key.encode()).digest()
        )
    )


def in_use(db, host):
    return (
        db.execute(
            """
        SELECT FROM native_permits WHERE host_id=%s UNION ALL SELECT FROM task_runs WHERE host_id=%s AND worker IS NOT NULL
        UNION ALL SELECT FROM usage_records WHERE host_id=%s AND NOT stopped
            AND state IN ('reserved','sent','running','unknown') LIMIT 1
        """,
            (host, host, host),
        ).fetchone()
        is not None
    )


def validate_origin(value):
    try:
        url = urlsplit(value)
        if (
            url.hostname
            and url.netloc
            and value == f"{url.scheme}://{url.netloc}"
            and "@" not in value
            and (url.port is None or url.port > 0)
            and re.fullmatch(r"[A-Za-z0-9.\-:\[\]_]+", url.netloc)
            and (
                url.scheme == "wss"
                or (
                    url.scheme == "ws"
                    and url.hostname in ("127.0.0.1", "localhost", "::1")
                )
            )
        ):
            return
    except ValueError:
        pass
    raise ValueError("请填写 wss://域名[:端口]，仅回环地址允许 ws")


def configure(db, host, body, old):
    data = body.deployment
    row = db.execute(
        "SELECT * FROM worker_deployments WHERE host_id=%s FOR UPDATE", (host,)
    ).fetchone()
    if not row and not data:
        if "reference" not in body.model_fields_set:
            raise ValueError("请填写服务端配置引用")
        return
    if body.transport != "worker" or not body.address:
        raise ValueError("纳管主机需要 Worker 连接方式和 SSH 地址")
    if row and any(
        old["config"][k] != getattr(body, k) for k in ("address", "port", "reference")
    ):
        raise ValueError("纳管主机的地址和引用已绑定，更换设备请新增主机")
    if row and row["state"] in BUSY:
        raise ValueError("请等待 Worker 部署或卸载结束")
    if row and body.enabled != old["config"]["enabled"]:
        raise ValueError("请使用主机的停用卸载或启用安装操作")
    if row and body.archived and row["state"] != "uninstalled":
        raise ValueError("请先完成 Worker 卸载，再归档")
    if not data:
        return
    if not row and "reference" in body.model_fields_set:
        raise ValueError("纳管主机引用由服务端自动分配")
    if old and not row:
        raise ValueError("请通过新增主机纳管 Worker")
    if row and row["username"] != data.username:
        raise ValueError("执行账号已绑定，切换账号请新增主机")
    validate_origin(data.origin)
    try:
        host_key = (
            asyncssh.import_public_key(data.host_key)
            .export_public_key()
            .decode()
            .strip()
        )
    except (ValueError, asyncssh.KeyImportError):
        raise ValueError("请读取并核对 SSH 主机公钥") from None
    password = data.password.get_secret_value() if data.password else ""
    if password:
        encrypted = cipher().encrypt(
            json.dumps(
                [host, body.address, body.port, data.username, host_key, password]
            ).encode()
        )
    elif row and row["host_key"] == host_key:
        encrypted = row["password_ciphertext"]
    else:
        raise ValueError("首次部署或变更公钥时请填写 SSH 密码")
    if not row and (not REVISION or not body.enabled or body.archived):
        raise ValueError("请启用主机并确认后端镜像包含 Git 版本")
    db.execute(
        """
        INSERT INTO worker_deployments(host_id,username,host_key,password_ciphertext,
            origin,codex_path,state,target) VALUES(%s,%s,%s,%s,%s,%s,'queued',%s)
        ON CONFLICT (host_id) DO UPDATE SET username=excluded.username,
            host_key=excluded.host_key,password_ciphertext=excluded.password_ciphertext,
            origin=excluded.origin,codex_path=excluded.codex_path,updated_at=now()
    """,
        (
            host,
            data.username,
            host_key,
            encrypted,
            data.origin,
            data.codex_path,
            REVISION,
        ),
    )


def disable(db, host, updated_at):
    # Same allocation lock as deploy and native send, held by guard_admin.
    row = db.execute(
        """SELECT h.config,d.state,d.updated_at FROM hosts h
           JOIN worker_deployments d ON d.host_id=h.id WHERE h.id=%s FOR UPDATE""",
        (host,),
    ).fetchone()
    if not row or row["config"]["archived"]:
        raise ValueError("请先恢复已归档主机，仅支持卸载纳管 Worker")
    if (
        row["state"] not in ("ready", "failed", "uninstall_failed")
        or row["updated_at"] != updated_at
    ):
        raise ValueError("Worker 状态已变化，请刷新主机列表")
    if in_use(db, host):
        raise ValueError("请先停止接单，等待运行结束并核对未知调用")
    db.execute(
        """UPDATE hosts SET config=jsonb_set(config,'{enabled}','false'),
           health='{}',checked_at=NULL,updated_at=now() WHERE id=%s""",
        (host,),
    )
    db.execute("DELETE FROM worker_links WHERE host_id=%s", (host,))
    db.execute(
        """UPDATE worker_deployments SET state='uninstall_queued',error=NULL,
           updated_at=now() WHERE host_id=%s""",
        (host,),
    )


def enqueue(db, host, target, *, reinstall=False):
    if not REVISION or target != REVISION:
        raise ValueError("后端版本已变化或不可用，请刷新页面")
    cfg = db.execute(
        "SELECT config FROM hosts WHERE id=%s FOR UPDATE", (host,)
    ).fetchone()
    if not cfg or cfg["config"]["enabled"] == reinstall or cfg["config"]["archived"]:
        raise ValueError("请先启用主机")
    if in_use(db, host):
        raise ValueError("请先停止接单，等待运行结束并核对未知调用")
    if not db.execute(
        """
        UPDATE worker_deployments SET state='queued',target=%s,updated_at=now(),error=NULL,pending_hash=NULL
        WHERE host_id=%s AND state=ANY(%s)
    """,
        (target, host, ["uninstalled"] if reinstall else ["ready", "failed"]),
    ).rowcount:
        raise ValueError("主机未纳管或已有部署任务")
    if reinstall:
        db.execute(
            "UPDATE hosts SET config=jsonb_set(config,'{enabled}','true'),updated_at=now() WHERE id=%s",
            (host,),
        )


def overview(db):
    result = {}
    for row in db.execute("""
        SELECT d.host_id,d.username,d.host_key,d.origin,d.codex_path,d.state,d.installed,
            d.error,d.updated_at,w.version,w.revision FROM worker_deployments d
            LEFT JOIN worker_links w ON w.host_id=d.host_id AND w.heartbeat>now()-interval '20 seconds'
    """):
        current = row.pop("revision") or row["installed"]
        version = row.pop("version")
        row.update(
            target=REVISION,
            current=current,
            expected_version=VERSION,
            outdated=bool(
                REVISION
                and (
                    (current and current != REVISION)
                    or (version and version != VERSION)
                )
            ),
            fingerprint=asyncssh.import_public_key(row["host_key"]).get_fingerprint(),
        )
        result[row.pop("host_id")] = row
    return result


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def claim(store):
    with store.session() as db:
        # Queueing holds the same short lock as Run allocation. Neither the
        # model scheduler nor other hosts wait on network or process startup.
        db.execute("SELECT pg_advisory_xact_lock(70701)")
        db.execute("""
            UPDATE worker_deployments SET state='failed',updated_at=now(),
                error=CASE WHEN state='connecting' THEN '等待 Worker 心跳超时，请检查回连地址和网关'
                    ELSE '部署超时或控制中心中断，请检查后重试' END
            WHERE (state='deploying' AND updated_at<now()-interval '6 minutes')
               OR (state='connecting' AND updated_at<now()-interval '90 seconds')
        """)
        db.execute("""
            UPDATE worker_deployments SET state='uninstall_failed',updated_at=now(),
                error='卸载超时或控制中心中断，请核对后重试'
            WHERE state='uninstalling' AND updated_at<now()-interval '6 minutes'
        """)
        row = db.execute("""
            SELECT d.*,h.config FROM worker_deployments d JOIN hosts h ON h.id=d.host_id
            WHERE d.state IN ('queued','uninstall_queued') ORDER BY d.updated_at LIMIT 1 FOR UPDATE OF d
        """).fetchone()
        if not row:
            return
        host = row["host_id"]
        if row["state"] == "uninstall_queued":
            if (
                row["config"]["enabled"]
                or row["config"]["archived"]
                or in_use(db, host)
            ):
                db.execute(
                    """UPDATE worker_deployments SET state='uninstall_failed',
                    error='主机状态已变化或仍有调用，请检查后重试',updated_at=now()
                    WHERE host_id=%s""",
                    (host,),
                )
                return
            row["claim"] = db.execute(
                """UPDATE worker_deployments
                SET state='uninstalling',updated_at=clock_timestamp()
                WHERE host_id=%s RETURNING updated_at""",
                (host,),
            ).fetchone()["updated_at"]
            row["projects"] = [
                p["path"]
                for p in db.execute(
                    "SELECT path FROM work_directories WHERE host_id=%s", (host,)
                )
            ]
            return row
        if (
            not REVISION
            or row["target"] != REVISION
            or in_use(db, host)
            or not row["config"]["enabled"]
            or row["config"]["archived"]
        ):
            db.execute(
                """UPDATE worker_deployments SET state='failed',updated_at=now(),
                error='版本或主机状态已变化，请检查后手动部署' WHERE host_id=%s""",
                (host,),
            )
            return
        row["token"] = secrets.token_urlsafe(36)
        db.execute(
            """UPDATE worker_deployments SET state='deploying',updated_at=now(),
            pending_hash=%s WHERE host_id=%s""",
            (token_hash(row["token"]), host),
        )
        return row


def bootstrap(row):
    return (
        "exec sh -ec "
        + shlex.quote(r"""
        umask 077
        export GIT_TERMINAL_PROMPT=0
        IFS= read -r reference || exit 26
        case "$reference" in ''|*[!A-Z0-9_]*) exit 26;; esac
        mkdir -p "$HOME/svr"
        cd "$HOME/svr"
        # Serialize clone, ownership check and migration across controllers.
        lock="$PWD/.lumine-worker-install.lock"
        mkdir "$lock" || exit 27
        trap 'rmdir "$lock"' EXIT
        folder=Lumine_work
        legacy="Lumine-worker-$reference"
        initialize=false
        if [ -e "$legacy" ] || [ -L "$legacy" ]; then
            [ ! -e "$folder" ] && [ ! -L "$folder" ] || exit 26
            folder=$legacy
            initialize=true
        elif [ ! -e "$folder" ] && [ ! -L "$folder" ]; then
            git clone --no-checkout --depth 1 "$1" "$folder" </dev/null || exit 21
            initialize=true
        fi
        [ ! -L "$folder" ] && cd "$folder" && [ -d .git ] &&
            [ "$(git remote get-url origin)" = "$1" ] || exit 22
        [ ! -L .lumine ] || exit 26
        if [ "$initialize" = true ] && [ ! -e .lumine ]; then
            mkdir .lumine
            printf '%s\n' "$reference" > .lumine/identity
        fi
        [ -f .lumine/identity ] && [ ! -L .lumine/identity ] &&
            [ "$(cat .lumine/identity)" = "$reference" ] || exit 26
        git fetch --depth 1 origin "$2" </dev/null || exit 21
        git checkout --detach "$2" </dev/null && git diff --quiet HEAD -- scripts src || exit 22
        sh scripts/worker.sh "$2"
    """)
        + " lumine "
        + shlex.join([REPOSITORY, row["target"]])
    )


def uninstall_command():
    # Send the controller's implementation so old installations can be removed.
    code = Path(__file__).with_name("uninstall_worker.py").read_text()
    return (
        "exec sh -ec "
        + shlex.quote("""
        export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
        if python3 -I -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
            exec python3 -I -c "$1"
        fi
        exec uv run --offline --no-project --python 3.13 python -I -c "$1"
    """)
        + " lumine "
        + shlex.quote(code)
    )


async def install(row):
    cfg = row["config"]
    host = row["host_id"]
    try:
        *identity, password = json.loads(cipher().decrypt(row["password_ciphertext"]))
        if identity != [
            host,
            cfg["address"],
            cfg["port"],
            row["username"],
            row["host_key"],
        ]:
            raise InvalidToken
    except (InvalidToken, ValueError):
        return "无法解密，请检查部署密钥或重新填写密码"
    removing = row["state"] == "uninstall_queued"
    if removing:
        command = uninstall_command()
        stdin = (
            json.dumps(
                {
                    "reference": cfg["reference"],
                    "host": host,
                    "repo": REPOSITORY,
                    "projects": row["projects"],
                    "revisions": [row["installed"], row["target"]],
                    "tokens": [row["token_hash"], row["pending_hash"]],
                }
            )
            + "\n"
        )
    else:
        command = bootstrap(row)
        stdin = (
            cfg["reference"]
            + "\n"
            + json.dumps(
                {
                    "reference": cfg["reference"],
                    "url": f"{row['origin']}/api/worker/{host}",
                    "token": row["token"],
                    "path": row["codex_path"],
                }
            )
            + "\n"
        )
    try:
        async with (
            asyncio.timeout(300),
            asyncssh.connect(
                cfg["address"],
                cfg["port"],
                username=row["username"],
                password=password,
                known_hosts=([asyncssh.import_public_key(row["host_key"])], [], []),
                client_keys=None,
                agent_path=None,
                config=None,
                connect_timeout=15,
                preferred_auth="password,keyboard-interactive",
            ) as conn,
        ):
            result = await conn.run(
                command,
                input=stdin,
                stdout=asyncssh.DEVNULL,
                stderr=asyncssh.DEVNULL,
            )
        if removing:
            return {
                0: None,
                22: "安装目录有本地改动、额外文件或登记的项目，请移出后重试",
                25: "无法确认 Worker 进程身份或退出状态，未删除目录",
                26: "Worker 安装目录、凭据或主机身份不匹配，未删除目录",
                27: "Worker 正在安装或启动，请稍后重试",
            }.get(result.exit_status, "卸载未完成，请检查远端安装目录及权限")
        return {
            0: None,
            21: "Git 克隆或拉取失败，请检查 Git、网络和提交",
            22: "Worker 目录不符或有本地修改",
            23: "安装 uv 失败，请检查 curl 和网络",
            24: "Python 或依赖安装失败",
            25: "旧进程退出或新进程启动失败",
            26: "Worker 目录身份不匹配或新旧目录冲突，请检查 ~/svr/Lumine_work",
            27: "Worker 目录正在部署或已锁定，请检查 ~/svr/.lumine-worker-install.lock",
        }.get(result.exit_status, "Worker 部署脚本执行失败")
    except asyncssh.PermissionDenied:
        return "SSH 登录失败，请检查账号和密码"
    except asyncssh.HostKeyNotVerifiable:
        return "SSH 公钥不匹配，请核实设备身份"
    except TimeoutError:
        return "SSH 操作超时"
    except (OSError, asyncssh.Error, ValueError):
        return "SSH 连接失败，请检查地址和端口"


def finish(store, row, error):
    with store.session() as db:
        if row["state"] == "uninstall_queued":
            db.execute(
                """UPDATE worker_deployments SET state=%s,error=%s,updated_at=now(),
                installed=CASE WHEN %s THEN NULL ELSE installed END,
                token_hash=CASE WHEN %s THEN NULL ELSE token_hash END,
                pending_hash=CASE WHEN %s THEN NULL ELSE pending_hash END
                WHERE host_id=%s AND state='uninstalling' AND updated_at=%s""",
                (
                    "uninstall_failed" if error else "uninstalled",
                    error,
                    not error,
                    not error,
                    not error,
                    row["host_id"],
                    row["claim"],
                ),
            )
            return
        db.execute(
            """UPDATE worker_deployments SET state=%s,error=%s,updated_at=now()
            WHERE host_id=%s AND pending_hash=%s AND state='deploying'""",
            (
                "failed" if error else "connecting",
                error,
                row["host_id"],
                token_hash(row["token"]),
            ),
        )


class Provisioner:
    def __init__(self, store):
        self.store = store
        self.scheduler = AsyncIOScheduler(timezone="UTC")
        self.jobs = set()

    def start(self):
        self.scheduler.add_job(self.poll, "interval", seconds=2, coalesce=True)
        self.scheduler.start()

    async def poll(self):
        if len(self.jobs) >= 4:
            return
        row = await asyncio.to_thread(claim, self.store)
        if row:
            job = asyncio.create_task(self.run(row))
            self.jobs.add(job)
            job.add_done_callback(self.jobs.discard)

    async def run(self, row):
        error = "操作中断，请检查主机后重试"
        try:
            error = await install(row)
        finally:
            await asyncio.to_thread(finish, self.store, row, error)

    async def close(self):
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)
            await asyncio.sleep(0)
        for job in list(self.jobs):
            job.cancel()
        await asyncio.gather(*self.jobs, return_exceptions=True)
