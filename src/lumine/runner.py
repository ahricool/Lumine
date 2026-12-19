import asyncio
import hashlib
import json
import logging
import os
import time
from uuid import uuid4

import psycopg

from .engine import finish, frozen, plan, rank, start
from .model import Agent, ModelError, Truncated
from .store import Store

logger = logging.getLogger(__name__)

# Bump when changing task semantics, prompts, eligibility or replay scoring.
EVALUATION_VERSION = 1


class Runner:
    def __init__(self, store: Store, agent: Agent):
        self.store = store
        self.agent = agent
        self.tasks = store.load()
        self.jobs = {}
        self.slot = asyncio.Lock()
        for task in self.tasks.values():
            if task["status"] in ("运行中", "排队中"):
                task.update(status="已暂停", stage="服务重启，等待继续")
                self.store.save(task)

    def signature(self) -> str:
        settings = [
            EVALUATION_VERSION,
            self.agent.name,
            self.agent.url,
            os.getenv("LUMINE_MODEL_REVISION", ""),
            os.getenv("DRSI_REPLAY_PARALLELISM_PENALTY", "0.05"),
        ]
        # Keep existing API signatures stable while separating Codex runs.
        if self.agent.provider == "codex":
            settings.append("codex")
        return hashlib.sha256(json.dumps(settings).encode()).hexdigest()

    def compatible(self, task: dict) -> bool:
        return task.get("signature") == self.signature()

    def create(self, params: dict, *, uid: int):
        task = {
            **params,
            "owner_id": uid,
            "id": uuid4().hex,
            "model": self.agent.name,
            "signature": self.signature(),
            "status": "待运行",
            "stage": "等待开始",
            "remaining": 0,
            "history": [],
            "world": None,
            "error": None,
            "calls": 0,
        }
        self.store.save(task)
        self.tasks[task["id"]] = task
        return task

    def launch(self, task, rounds):
        queued = dict(
            task, status="排队中", remaining=rounds, error=None, stage="等待执行"
        )
        self.store.save(queued)
        task.update(queued)
        self.jobs[task["id"]] = asyncio.create_task(self.run(task))

    async def pause(self, task):
        job = self.jobs.get(task["id"])
        if job and not job.done():
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)
            task.update(status="已暂停", stage="已保存进度")
            self._save_result(task)

    def _save_result(self, task):
        try:
            self.store.save(task)
        except psycopg.Error:
            task.update(
                status="失败",
                stage="保存失败",
                error="数据库暂不可用，最新进度未保存。",
            )
            raise

    async def run(self, task):
        try:
            async with self.slot:
                task["status"] = "运行中"
                while task["remaining"]:
                    await self.cycle(task)
                task.update(status="已完成", stage="本次预算已用完")
        except ModelError as exc:
            task.update(status="失败", error=str(exc))
        except Exception:
            logger.exception("Task failed: %s", task["id"])
            task.update(status="失败", error="内部错误，请查看服务日志。")
        # Cancelled jobs are saved by pause() after their status is updated.
        try:
            self._save_result(task)
        except psycopg.Error:
            logger.error("Failed to save task %s", task["id"])

    async def attempt(self, task, node):
        world = task["world"]
        branch = node["branch"]
        parent = next(
            (n for n in reversed(world["nodes"]) if n["branch"] == branch),
            world["best"],
        )
        if "answer" not in node:
            task["calls"] += 1
            try:
                node["answer"] = await self.agent.propose(task, branch, parent)
            except Truncated as exc:
                note = "生成达到长度限制，答案被截断。请缩短输出。"
                node.update(
                    answer=str(exc),
                    score=0,
                    issues=[note],
                    feedback=note,
                    truncated=True,
                )
            self.store.save(task)
        if "score" not in node:
            task["calls"] += 1
            review = await self.agent.evaluate(task, node["answer"])
            answer = node["answer"]
            issues = [
                f"缺少「{word}」"
                for word in task.get("required", [])
                if word not in answer
            ]
            if task.get("max_chars") and len(answer) > task["max_chars"]:
                issues.append(f"共 {len(answer)} 字符，限制 {task['max_chars']} 字符")
            feedback = "；".join([*issues, review.feedback])
            node.update(
                model_score=review.score,
                issues=issues,
                feedback=feedback,
                score=review.score if not issues else 0,
            )
            self.store.save(task)

    async def cycle(self, task):
        history = task["history"]
        if task["world"] is None:
            task["world"] = start(history[-1] if history else None)
        world = task["world"]
        while len(world["nodes"]) < task["budget"]:
            task["stage"] = "在线探索"
            batch = world.setdefault("pending", plan(world, task["budget"]))
            results = await asyncio.gather(
                *(self.attempt(task, n) for n in batch), return_exceptions=True
            )
            for result in results:
                if isinstance(result, Exception):
                    raise result
            world["nodes"].extend(world.pop("pending"))
            self.store.save(task)
        task["stage"] = "离线学习"
        pool = [frozen(w) for w in [*history, world]]
        if "rankings" not in world:
            world["rankings"] = [rank(world["policy"], pool)]
        # Each revision receives the score and trajectory of earlier proposals.
        while len(world["rankings"]) < 3:
            task["calls"] += 1
            proposed = await self.agent.rewrite(task)
            world["rankings"].append(rank(proposed, pool))
            self.store.save(task)
        finish(world)
        world["time"] = time.time()
        history.append(world)
        task["remaining"] -= 1
        task["world"] = None
        self.store.save(task)
