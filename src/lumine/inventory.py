"""Concurrent health checks. A short DB reservation suppresses duplicate polling."""

import asyncio
import time

import asyncssh
import httpx
import psycopg
from psycopg.types.json import Jsonb

from .resources import AgentSpec, available_engines, scrub, without_legacy_pool
from .runtime import build


def resources(db):
    hosts = {
        h["id"]: h
        for h in db.execute("""SELECT h.*, EXISTS(SELECT FROM worker_deployments d WHERE d.host_id=h.id
        AND d.state IN ('queued','deploying','connecting')) deploying,
        coalesce(checked_at>now()-CASE WHEN config->>'transport'='worker' THEN interval '20 seconds' ELSE interval '90 seconds' END,false) fresh,
        (select count(*) from task_runs where worker is not null and host_id=h.id) + (SELECT count(*) FROM native_permits WHERE host_id=h.id) used
        FROM hosts h order by id""")
    }
    for host in hosts.values():
        host["config"] = without_legacy_pool(host["config"])
    agents = list(
        db.execute("""SELECT *, (select count(*) from task_runs where worker is not null and agent_id=a.id) + (SELECT count(*) FROM native_permits WHERE agent_id=a.id) used
        FROM agents a order by id""")
    )
    for agent in agents:
        if agent["config"].get("engine"):
            agent["config"]["capacity"] = hosts[agent["host_id"]]["config"]["capacity"]
    return hosts, agents


def readiness(host, spec, runtime, *, project=False, mode=None):
    cfg = host["config"]
    if (
        not cfg["enabled"]
        or cfg["archived"]
        or cfg["maintenance"]
        or not cfg["accepting"]
    ):
        return "主机已停用、维护或停止接单"
    if host.get("deploying"):
        return "Worker 正在部署"
    if not spec["enabled"] or spec["archived"]:
        return "Agent 已停用"
    # Worker RSI and the workbench use the host CLI, including for legacy profiles.
    text_only = cfg["transport"] != "worker" or mode == "direct"
    if text_only and (spec["permission"] != "text" or spec["tools"]):
        return "当前 Runtime 只允许纯文本且禁止工具"
    if runtime.validate():
        return "服务端凭据或 Runtime 配置不完整"
    health = host["health"]
    if not host["fresh"] or not health.get("online"):
        return health.get("error") or "等待主机健康检查"
    if (
        spec.get("engine")
        and cfg["transport"] != "worker"
        and spec["engine"] != cfg["runtime"]
    ):
        return "执行器与主机不匹配"
    if cfg["transport"] == "worker":
        if spec.get("engine", "codex") not in available_engines(health):
            return "该主机当前未检测到所选 CLI"
    elif cfg["runtime"] == "codex" and not health.get("version"):
        return "Codex 不可用"
    if (
        not project
        and spec["directory"]
        and spec["directory"] not in health.get("directories", [])
    ):
        return "文本任务临时目录不可用"
    if "models" in health and runtime.client.name not in health["models"]:
        return "模型不在服务目录中"
    return ""


class Inventory:
    def __init__(self, store, base):
        self.store = store
        self.base = base
        self.jobs = set()

    def reserve(self, key=None):
        with self.store.session() as db:
            rows = db.execute(
                """UPDATE hosts SET probe_after=now()+interval '30 seconds'
                WHERE id IN (SELECT id FROM hosts WHERE
                (id=%s OR (%s::int IS NULL AND probe_after<=now() AND config->>'enabled'='true'))
                AND config->>'transport'<>'worker' AND config->>'archived'='false' ORDER BY probe_after LIMIT 32 FOR UPDATE SKIP LOCKED)
                RETURNING id,config,updated_at,probe_after""",
                (key, key),
            ).fetchall()
            if rows:
                directories = {
                    r["host_id"]: r["dirs"]
                    for r in db.execute(
                        """SELECT host_id,array_agg(DISTINCT config->>'directory') dirs FROM agents
                    WHERE host_id=ANY(%s) AND config->>'directory'<>'' GROUP BY host_id""",
                        ([h["id"] for h in rows],),
                    )
                }
                for h in rows:
                    h["dirs"] = directories.get(h["id"], [])
            return rows

    async def check(self, h):
        start = time.monotonic()
        try:
            adapter = build(
                self.base,
                h["config"],
                AgentSpec(host_id=h["id"], name="检查").model_dump(),
            )
            if adapter.validate():
                result = {"online": False, "error": adapter.validate()}
            else:
                async with asyncio.timeout(20):
                    data = await adapter.detect(h["dirs"])
                result = dict(
                    data, online=True, latency=round(1000 * (time.monotonic() - start))
                )
                if not data.get("version") and h["config"]["runtime"] == "codex":
                    result["error"] = "未检测到 Codex CLI"
        except asyncssh.HostKeyNotVerifiable:
            result = {"online": False, "error": "SSH 公钥不匹配"}
        except asyncssh.PermissionDenied:
            result = {"online": False, "error": "SSH 认证失败"}
        except (
            OSError,
            asyncssh.Error,
            httpx.HTTPError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
        ):
            result = {
                "online": False,
                "error": "连接、认证或采集失败，请检查主机和 Runtime",
            }
        result = scrub(result)

        def save():
            with self.store.session() as db:
                db.execute(
                    """UPDATE hosts SET health=%s,checked_at=now(),
                    last_success=CASE WHEN %s THEN now() ELSE last_success END
                    WHERE id=%s AND updated_at=%s AND probe_after=%s""",
                    (
                        Jsonb(result),
                        result["online"],
                        h["id"],
                        h["updated_at"],
                        h["probe_after"],
                    ),
                )

        await asyncio.to_thread(save)
        return result

    async def poll(self):
        async def one(host):
            try:
                await self.check(host)
            except psycopg.Error:
                pass

        try:
            while True:
                try:
                    for h in await asyncio.to_thread(self.reserve):
                        job = asyncio.create_task(one(h))
                        self.jobs.add(job)
                        job.add_done_callback(self.jobs.discard)
                except psycopg.Error:
                    pass
                await asyncio.sleep(2)
        finally:
            for job in list(self.jobs):
                job.cancel()
            await asyncio.gather(*self.jobs, return_exceptions=True)
