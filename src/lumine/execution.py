"""Execution scoped to one lease. No process-local state decides ownership."""

import asyncio
import time
from contextvars import ContextVar

from .calls import mark_sent, reserve
from .codex_ssh import CodexSSH
from .engine import finish, frozen, plan, rank, start
from .model import Agent, ModelError, Truncated, Uncertain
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
        self.answered = ContextVar("answered", default=None)

    def update(self, method, *args):
        with self.queue.fenced(self.lease) as (db, row):
            if row["state"] != "running" or row["overdue"]:
                raise Lost
            return method(db, row, *args)

    def sending(self, db, row, usage, method):
        mark_sent(db, row, usage)
        operation = {
            "propose": "生成候选",
            "evaluate": "评估答案",
            "rewrite": "策略改写",
            "direct": "直接执行",
        }[method]
        if row["snapshot"]["host"]["runtime"] == "codex":
            event(
                db,
                row,
                "connect",
                operation
                + " · "
                + (
                    "发送到 Worker"
                    if row["snapshot"]["host"]["transport"] == "worker"
                    else "建立 SSH 连接"
                ),
            )

    def cancel_unsent(self, usage):
        # Only the dispatch coroutine can prove the adapter was never invoked.
        # If ownership expired, leave reconciliation to the new owner.
        with self.queue.fenced(self.lease) as (db, row):
            if db.execute(
                """UPDATE usage_records SET state='cancelled',stopped=true,
                sent_at=NULL,ended_at=clock_timestamp()
                WHERE id=%s AND run_id=%s AND epoch=%s AND state='sent'""",
                (usage, row["id"], row["epoch"]),
            ).rowcount:
                db.execute(
                    "UPDATE task_runs SET calls=calls-1,inflight=inflight-1 WHERE id=%s",
                    (row["id"],),
                )
                event(db, row, "call_end", f"调用 #{usage} · 发送前取消")

    def received(self, record, state):
        with self.queue.fenced(self.lease) as (db, row):
            if row["overdue"]:
                return
            if not db.execute(
                """UPDATE usage_records SET ended_at=clock_timestamp(),model=%s,tokens=%s,
                cost_usd=%s,state=%s,stopped=true,received_at=clock_timestamp()
                WHERE id=%s AND epoch=%s AND run_id=%s AND state IN ('running','sent')""",
                (
                    record.model,
                    record.tokens,
                    record.cost,
                    state,
                    record.call_id,
                    row["epoch"],
                    row["id"],
                ),
            ).rowcount:
                raise Lost
            db.execute(
                """UPDATE task_runs SET actual_model=coalesce(%s,actual_model),inflight=inflight-%s WHERE id=%s""",
                (record.model, int(state != "received"), row["id"]),
            )
            if record.model:
                event(
                    db,
                    row,
                    "model",
                    record.model
                    + (
                        f" · {record.tokens} tokens"
                        if record.tokens is not None
                        else ""
                    ),
                )
            if state != "received":
                event(
                    db,
                    row,
                    "call_end",
                    f"调用 #{record.call_id} · "
                    + ("已确认终止" if state == "cancelled" else "明确失败"),
                )

    async def call(self, method, *args):
        delay = 0.08
        while True:
            usage = await asyncio.to_thread(self.update, reserve, method)
            if usage:
                break
            if delay == 0.08:
                await asyncio.to_thread(
                    self.update, event, "capacity", "等待主机调用名额"
                )
            await asyncio.sleep(delay)
            delay = min(0.75, delay * 1.4)
        record = Receipt(call_id=usage)

        async def dispatch():
            # Cancelling to_thread does not cancel its database transaction.
            # Resolve the write before compensating, still before handoff.
            write = asyncio.create_task(
                asyncio.to_thread(self.update, self.sending, usage, method)
            )
            try:
                await asyncio.shield(write)
            except asyncio.CancelledError:
                await write
                await asyncio.to_thread(self.cancel_unsent, usage)
                raise
            self.task["calls"] += 1
            record.before_send = None

        # SSH must also pass its process-local gate. Until then the durable
        # reservation is cancellable without claiming an external request.
        if isinstance(getattr(self.runtime.client, "ssh", None), CodexSSH):
            record.before_send = dispatch
        else:
            await dispatch()
        token = receipt.set(record)
        outcome = None
        try:
            value = await self.runtime.execute(method, self.task, *args)
            outcome = "received"
            return value
        except Truncated:
            outcome = "received" if method == "propose" else "failed"
            raise
        except Uncertain:
            raise
        except ModelError:
            outcome = "cancelled" if record.cancelled else "failed"
            raise
        except asyncio.CancelledError:
            if record.cancelled or not isinstance(self.runtime.client, Agent):
                outcome = "cancelled"
            raise
        finally:
            receipt.reset(token)
            if outcome and record.before_send is None:
                await asyncio.to_thread(self.received, record, outcome)
                if outcome == "received":
                    self.answered.set(usage)

    async def save(self, output="", *, answered=False):
        usage = self.answered.get()

        def persist(db, row, task):
            # A response is safe to resume past only once its checkpoint commits.
            if answered:
                if (
                    not usage
                    or not db.execute(
                        """UPDATE usage_records SET state='committed'
                    WHERE id=%s AND run_id=%s AND epoch=%s AND state='received'""",
                        (usage, row["id"], row["epoch"]),
                    ).rowcount
                ):
                    raise Lost
                db.execute(
                    "UPDATE hosts SET last_execution=clock_timestamp() WHERE id=%s",
                    (row["host_id"],),
                )
                db.execute(
                    "UPDATE task_runs SET inflight=inflight-1 WHERE id=%s", (row["id"],)
                )
            checkpoint(db, task)
            if output:
                event(db, row, "output", output)
            event(db, row, "checkpoint", task["stage"])

        import copy

        async with self.writes:
            await asyncio.to_thread(
                self.update,
                persist,
                copy.deepcopy(
                    self.task, {id(self.task["history"]): self.task["history"]}
                ),
            )
            self.answered.set(None)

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

    async def batch(self, task, nodes):
        async def attempt(node):
            try:
                await self.attempt(task, node)
            except Uncertain:
                # An unknown request can hold the last shared permit until
                # human review. Siblings cannot wait for it to become free.
                raise
            except Exception as exc:  # noqa: BLE001 - re-raised after siblings finish
                return exc

        if task.get("directory_id") and task.get("project_write"):
            # An evaluation must see its candidate's changes before the next writer.
            for node in nodes:
                await self.attempt(task, node)
            return
        jobs = [asyncio.create_task(attempt(node)) for node in nodes]
        try:
            results = await asyncio.gather(*jobs)
        except Uncertain:
            for job in jobs:
                if not job.done():
                    job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
            raise
        for error in results:
            if error is not None:
                raise error

    async def cycle(self, task):
        history = task["history"]
        if task["world"] is None:
            task["world"] = start(history[-1] if history else None)
        world = task["world"]
        while len(world["nodes"]) < task["budget"]:
            task["stage"] = "在线探索"
            batch = world.setdefault("pending", plan(world, task["budget"]))
            await self.batch(task, batch)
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
