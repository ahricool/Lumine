"""Shared exploration decisions, with upstream DREAM-RSI replay and Eq. 1."""

from typing import Literal

from dream_rsi.env import TraceEnv
from dream_rsi.env.trace.raw import RAW_TRACE_VERSION, CellRaw, RawNode, RawTrace
from dream_rsi.env.trace_store import TraceStore
from dream_rsi.learning.heuristic_search.eval import _pareto_summary
from pydantic import BaseModel

DIRECTIONS = ("直接求解", "替代思路", "反思改进")
DEPTH = 3
BETAS = (0, 0.25, 0.5, 0.75, 1)


class Policy(BaseModel):
    mode: Literal["balanced", "depth", "greedy"]
    first: Literal[0, 1, 2]
    width: Literal[1, 2, 3]


INITIAL = Policy(mode="balanced", first=0, width=2).model_dump()


def choose(
    policy: dict, seen: list[list[int]], legal: set[int], remaining: int
) -> list[int]:
    """Only revealed prefixes and the current frontier enter a decision."""

    def priority(b):
        scores = seen[b]
        order = (b - policy["first"]) % 3
        match policy["mode"]:
            case "depth":
                return (-len(scores), order)
            case "greedy":
                return (-(scores[-1] if scores else 70), order)
            case _:
                return (len(scores), order)

    return sorted(legal, key=priority)[: min(remaining, policy["width"])]


def start(previous: dict | None) -> dict:
    return {
        "number": previous["number"] + 1 if previous else 1,
        "policy": previous["next_policy"] if previous else INITIAL,
        "nodes": [],
        "best": previous["best"] if previous else None,
    }


def plan(world: dict, budget: int):
    seen = [[], [], []]
    for n in world["nodes"]:
        seen[n["branch"]].append(n["score"])
    legal = {i for i in range(3) if len(seen[i]) < DEPTH}
    branches = choose(world["policy"], seen, legal, budget - len(world["nodes"]))
    return [
        {
            "branch": b,
            "depth": len(seen[b]) + 1,
            "step": len(world["nodes"]) + i + 1,
            "round": world["number"],
        }
        for i, b in enumerate(branches)
    ]


def frozen(world: dict) -> TraceStore:
    nodes = []
    for node in world["nodes"]:
        b, d = node["branch"], node["depth"]
        nodes.append(
            RawNode(
                id=f"{b}.{d}",
                branch=b,
                attempt=d - 1,
                parent_id=f"{b}.{d - 1}" if d > 1 else None,
                intent=DIRECTIONS[b],
                tags=[],
                path="",
                status="done",
                raw=CellRaw(
                    evaluated=True, combined_score=node["score"], n_valid=1, n_total=1
                ),
            )
        )
    return TraceStore(
        RawTrace(
            version=RAW_TRACE_VERSION,
            workspace="",
            exported_at="",
            n_problems=1,
            baseline=CellRaw(),
            nodes=nodes,
        )
    )


def replay(store: TraceStore, policy: dict, beta: float) -> dict:
    env = TraceEnv(store, "replay", max_workers=3)
    size = len(store.raw.nodes)
    budget = 1 + round((size - 1) * beta)
    seen = [[], [], []]
    while not env.done and env.budget_spent < budget:
        actions = {env.meta(cid).branch: cid for cid in env.legal_actions()}
        branches = choose(policy, seen, set(actions), budget - env.budget_spent)
        for event in env.probe_batch([actions[b] for b in branches]):
            seen[event.branch].append(event.score)
    return {
        "best": env.best_so_far,
        "total_budget": env.budget_spent,
        "effective_sequential_rounds": env.effective_sequential_rounds,
        "order": env.revealed_order,
    }


def rank(policy: dict, pool: list[TraceStore]) -> dict:
    grid = []
    for beta in BETAS:
        rows = []
        for i, store in enumerate(pool):
            rows.append(
                {
                    "name": str(i + 1),
                    "run_best": max(n.raw.combined_score for n in store.raw.nodes),
                    "n_evaluated": len(store.raw.nodes),
                    **replay(store, policy, beta),
                }
            )
        grid.append({"beta": beta, "status": "ok", "per_trace": rows})
    summary = _pareto_summary(grid)
    return {
        "policy": policy,
        "score": summary["reward"],
        "auc": summary["auc"],
        "penalty": summary["parallel_penalty"],
        "scored": summary["n_traces_scored"],
        "sweep": [{"beta": g["beta"], **g["per_trace"][-1]} for g in grid],
    }


def finish(world: dict):
    eligible = (
        n for n in world["nodes"] if not n.get("issues") and not n.get("truncated")
    )
    winner = max(eligible, key=lambda n: n["score"], default=None)
    world["selected"] = winner["step"] if winner else None
    world["improved"] = winner is not None and (
        world["best"] is None or winner["score"] > world["best"]["score"]
    )
    if world["improved"]:
        world["best"] = winner
    best = max(world["rankings"], key=lambda r: r["score"])
    world["next_policy"] = best["policy"]
    world["replay_score"] = best["score"]
    world["previous_score"] = world["rankings"][0]["score"]
