"""Execution scoped to one lease. No process-local state decides ownership."""

import asyncio
import time
from dataclasses import asdict

from .engine import finish, frozen, plan, rank, start
from .model import ModelError, Truncated
from .runtime import Receipt, receipt
from .scheduler import Lost
from .store import checkpoint, event


class Execution:
    def __init__(self, queue, assignment):
        self.queue = queue
        self.lease = assignment.row
        self.runtime = assignment.runtime
        self.task = assignment.task
        self.writes = asyncio.Lock()

    def update(self, method, *args):
        with self.queue.fenced(self.lease) as (db, row):
            if row["state"] != "running" or row["overdue"]:
                raise Lost
            return method(db, row, *args)

    def reserve(self, db, row, method):
        if row["calls"] >= row["snapshot"]["calls"]:
            raise ModelError("本次调用预算已用尽")
        db.execute(
            "UPDATE task_runs SET calls=calls+1,inflight=inflight+1 WHERE id=%s",
            (row["id"],),
        )
        usage = db.execute(
            "INSERT INTO usage_records(run_id,operation) VALUES(%s,%s) RETURNING id",
            (row["id"], method),
        ).fetchone()
        event(
            db,
            row,
            "call",
            {
                "propose": "生成候选",
                "evaluate": "评估答案",
                "rewrite": "策略改写",
                "direct": "直接执行",
            }[method],
        )
        if row["snapshot"]["host"]["runtime"] == "codex":
            event(
                db,
                row,
                "connect",
                "发送到 Worker"
                if row["snapshot"]["host"].get("transport") == "worker"
                else "建立 SSH 连接",
            )
        return usage["id"]

    def received(self, db, row, record, usage):
        db.execute(
            """UPDATE usage_records SET ended_at=clock_timestamp(),model=%(model)s,tokens=%(tokens)s,
            cost_usd=%(cost)s WHERE id=%(id)s""",
            {**asdict(record), "id": usage},
        )
        db.execute(
            """UPDATE task_runs SET actual_model=coalesce(%s,actual_model)
            WHERE id=%s""",
            (record.model, row["id"]),
        )
        if record.model:
            event(
                db,
                row,
                "model",
                record.model
                + (
                    " · " + str(record.tokens) + " tokens"
                    if record.tokens is not None
                    else ""
                ),
            )

    async def call(self, method, *args):
        async with self.writes:
            usage = await asyncio.to_thread(self.update, self.reserve, method)
            self.task["calls"] += 1
        record = Receipt()
        token = receipt.set(record)
        try:
            return await self.runtime.execute(method, self.task, *args)
        finally:
            receipt.reset(token)
            async with self.writes:
                await asyncio.to_thread(self.update, self.received, record, usage)

    async def save(self, output="", *, answered=False):
        def persist(db, row, task):
            # A response is safe to resume past only once its checkpoint commits.
            if answered:
                db.execute(
                    "UPDATE task_runs SET inflight=inflight-1 WHERE id=%s", (row["id"],)
                )
            checkpoint(db, task)
            if output:
                event(db, row, "output", output)
            event(db, row, "checkpoint", task["stage"])

        import copy

        async with self.writes:
            await asyncio.to_thread(self.update, persist, copy.deepcopy(self.task))

    async def run(self):
        task = self.task
        task["model"] = task.get("actual_model") or self.runtime.client.name
        task.update(status="运行中", state="running", stage="开始执行")
        if task.get("mode") == "direct":
            if task.get("result") and task["remaining"] == 0:
                return
            task["stage"] = "直接执行"
            task["result"] = await self.call("direct")
            task["remaining"] = 0
            await self.save(task["result"], answered=True)
        else:
            while task["remaining"]:
                await self.cycle(task)

    async def attempt(self, task, node):
        world = task["world"]
        branch = node["branch"]
        parent = next(
            (n for n in reversed(world["nodes"]) if n["branch"] == branch),
            world["best"],
        )
        if "answer" not in node:
            try:
                node["answer"] = await self.call("propose", branch, parent)
            except Truncated as exc:
                note = "生成达到长度限制，答案被截断。请缩短输出。"
                node.update(
                    answer=str(exc),
                    score=0,
                    issues=[note],
                    feedback=note,
                    truncated=True,
                )
            await self.save(node["answer"], answered=True)
        if "score" not in node:
            review = await self.call("evaluate", node["answer"])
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
            await self.save(answered=True)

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
            await self.save()
        task["stage"] = "离线学习"
        pool = [frozen(w) for w in [*history, world]]
        if "rankings" not in world:
            world["rankings"] = [await asyncio.to_thread(rank, world["policy"], pool)]
        # Each revision receives the score and trajectory of earlier proposals.
        while len(world["rankings"]) < 3:
            proposed = await self.call("rewrite")
            world["rankings"].append(await asyncio.to_thread(rank, proposed, pool))
            await self.save(answered=True)
        finish(world)
        world["time"] = time.time()
        history.append(world)
        task["remaining"] -= 1
        task["world"] = None
        await self.save()
