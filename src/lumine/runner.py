"""Lifecycle of local workers. PostgreSQL owns the queue, including after restart."""

import asyncio
import logging
from uuid import uuid4

import psycopg
from psycopg.types.json import Json

from . import projects
from .execution import Execution
from .inventory import Inventory
from .model import Agent, ModelError, Truncated
from .resources import defaults, digest, scrub, seed
from .runtime import fingerprint
from .scheduler import Lost, Scheduler, authorize
from .store import codex_identity, event

logger = logging.getLogger(__name__)
EVALUATION_VERSION = 1


class Runner:
    def __init__(self, store, agent, *, control_center=False):
        self.store = store
        self.agent = agent
        self.worker_only = control_center and agent.provider == "codex"
        self.jobs = {}
        self.running = set()
        self.queue = Scheduler(self)
        self.inventory = Inventory(store, agent)
        self.background = None
        seed(store, agent, control_center=control_center and isinstance(agent, Agent))
        # Explicitly injected test/embedded adapters implement their own availability.
        if not isinstance(agent, Agent):
            with store.connect() as db:
                db.execute("""update hosts set health='{"online":true}',checked_at=now()
                    where config->>'reference'='ENV'""")

    @property
    def tasks(self):
        class Lookup:
            def __getitem__(_, key):
                return self.store.get(key)

        return Lookup()

    def signature(self, client=None, spec=None, task=None, legacy=False):
        return fingerprint(
            client or self.agent,
            spec or defaults(self.agent)[1],
            task or {},
            EVALUATION_VERSION,
            legacy,
        )

    def incompatibility(self, task):
        if reason := task.get("read_only_reason"):
            return reason
        if self.worker_only and not task.get("strategy"):
            return "默认 SSH 执行已停用，请用 Worker 新建任务"
        prior = (
            task.get("history")
            or (task.get("world") or {}).get("nodes")
            or any("answer" in n for n in (task.get("world") or {}).get("pending", []))
        )
        if (
            "codex_provider" in task
            or (prior and not task.get("strategy") and self.agent.provider == "codex")
        ) and not codex_identity(task):
            return "无法确认历史 Codex 模型与提供商身份，仅可查看历史"
        if not self._signature_matches(task):
            return "模型或评估版本不兼容"
        return None

    def compatible(self, task):
        return not self.incompatibility(task)

    def _signature_matches(self, task):
        if not task.get("signature"):
            return False
        if task.get("strategy"):
            return task["signature"] == digest([EVALUATION_VERSION, task.get("mode")])
        if task.get("pin") and hasattr(self.agent, "ssh"):
            ssh = self.agent.ssh
            pin = task["pin"]
            if pin[0] == digest([ssh.host, ssh.port]) and pin[1] != digest(
                ssh.host_key
            ):
                return False
        return task["signature"] in (
            self.signature(task=task),
            self.signature(legacy=True),
        )

    def create(self, params, *, uid):
        task = dict(
            scrub(params),
            owner_id=uid,
            id=uuid4().hex,
            model=self.agent.name,
            status="待运行",
            stage="等待开始",
            remaining=0,
            history=[],
            world=None,
            error=None,
            calls=0,
        )
        if task.get("strategy"):
            task["signature"] = digest([EVALUATION_VERSION, task.get("mode")])
            task["model"] = task.get("model_filter") or "待分配"
        else:
            task["signature"] = self.signature(task=task)
            if hasattr(self.agent, "ssh"):
                ssh = self.agent.ssh
                task["pin"] = [digest([ssh.host, ssh.port]), digest(ssh.host_key)]
        with self.store.session() as db:
            # Pin JSON resource references until the task is visible to deletion.
            db.execute("SELECT pg_advisory_xact_lock_shared(70701)")
            user = db.execute(
                "SELECT id,role,enabled FROM users WHERE id=%s", (uid,)
            ).fetchone()
            if task.get("directory_id") and task.get("mode") == "rsi":
                if not task.get("agent_id"):
                    raise ValueError("请选择该工作目录绑定的 Agent")
                directory = projects.allowed(
                    db, uid, task["directory_id"], task["agent_id"]
                )
                if task.get("host_id") not in (None, directory["host_id"]):
                    raise ValueError("工作目录不属于所选主机")
                task.update(
                    host_id=directory["host_id"],
                    directory_path=directory["path"],
                    project_write=True,
                )
            elif task.get("directory_id"):
                raise ValueError("仅 RSI 任务支持指定工作目录")
            authorize(db, user, task)
            db.execute(
                "INSERT INTO tasks(id,owner_id,body) VALUES(%s,%s,%s)",
                (
                    task["id"],
                    uid,
                    Json({k: v for k, v in task.items() if k != "owner_id"}),
                ),
            )
            event(db, {"task_id": task["id"], "owner_id": uid}, "created", "创建任务")
        return task

    def start(self):
        if not self.background:
            self.background = asyncio.create_task(self.dispatch())

    async def close(self):
        self.store.signals.closing = True
        if self.background:
            self.background.cancel()
            await asyncio.gather(self.background, return_exceptions=True)
        for job in list(self.running):
            job.cancel()
        await asyncio.gather(*self.running, return_exceptions=True)

    def launch(self, task, rounds):
        task.update(self.queue.enqueue(task["id"], task["owner_id"], rounds))
        self.start()
        self.jobs[task["id"]] = asyncio.create_task(self.wait(task))

    async def wait(self, task):
        while True:
            await asyncio.sleep(0.05)
            current = await asyncio.to_thread(self.store.get, task["id"])
            task.update(current)
            if current["state"] not in (
                "assigned",
                "running",
                "starting",
                "queued",
                "pausing",
                "cancelling",
            ):
                return

    async def pause(self, task):
        try:
            task.update(self.queue.control(task["id"], task["owner_id"], "pause"))
            if task["state"] == "pausing":
                await self.wait(task)
        except psycopg.Error:
            task.update(status="失败", stage="保存失败")
            raise

    async def dispatch(self):
        while True:
            try:
                assignment = await asyncio.to_thread(self.queue.claim)
                if assignment:
                    job = asyncio.create_task(self.execute(assignment))
                    self.running.add(job)
                    job.add_done_callback(self.running.discard)
                    continue
                if self.queue.more:
                    await asyncio.sleep(0.02)
                    continue
            except Exception as exc:  # noqa: BLE001 - never lose the scheduler loop
                logger.error("调度失败 %s", type(exc).__name__)
            await self.store.signals.wait("queue", 1.2 if self.store.pool else 0.2)

    async def watch(self, row):
        while True:
            await asyncio.sleep(0.6)
            state = await asyncio.to_thread(self.queue.pulse, row)
            if state != "running":
                return state

    async def execute(self, item):
        lease = item.row
        state, reason = "interrupted", "服务停止，确认后可继续"
        jobs = []
        try:
            if not await asyncio.to_thread(self.queue.begin, lease):
                return
            job = asyncio.create_task(Execution(self.queue, item).run())
            watch = asyncio.create_task(self.watch(lease))
            jobs = [job, watch]
            done, _ = await asyncio.wait(
                jobs, timeout=item.seconds, return_when=asyncio.FIRST_COMPLETED
            )
            if watch in done:
                if watch.result() == "offline":
                    state, reason = "interrupted", "主机离线"
            elif job in done:
                job.result()
                state, reason = "completed", "本次预算已完成"
            else:
                state, reason = "timeout", "任务执行超时"
        except Lost:
            pass
        except Truncated:
            state, reason = "failed", "模型输出被截断"
        except ModelError as exc:
            state, reason = "failed", scrub(str(exc))
        except Exception as exc:  # noqa: BLE001 - isolate failures, never log input
            logger.error("执行异常 %s", type(exc).__name__)
            state, reason = "waiting", "执行异常，结果未知，请核对后继续"
        finally:
            for j in jobs:
                j.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
            await item.runtime.close()
            try:
                await asyncio.to_thread(
                    self.queue.finish, lease, state, reason, item.task
                )
            except (Lost, psycopg.Error):
                pass
