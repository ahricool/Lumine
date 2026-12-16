import pytest

from lumine.engine import BETAS, INITIAL, finish, frozen, plan, rank, replay, start


def tree(scores):
    world = start(None)
    for i, score in enumerate(scores):
        world["nodes"].append(
            {"step": i + 1, "branch": i % 3, "depth": 1 + i // 3, "score": score}
        )
    return world


def test_replay_respects_prefix_and_budget():
    store = frozen(tree([5, 10, 30, 80, 90, 100, 50]))
    for beta in BETAS:
        row = replay(store, INITIAL, beta)
        assert len(row["order"]) == row["total_budget"] == 1 + round(beta * 6)
        seen = set()
        for node in row["order"]:
            b, d = map(int, node.split("."))
            assert d == 1 or f"{b}.{d - 1}" in seen
            assert node not in seen
            seen.add(node)
    assert replay(store, INITIAL, 0)["best"] == 5
    assert replay(store, INITIAL, 1)["best"] == 100


def test_official_pareto_objective(monkeypatch):
    monkeypatch.setenv("DRSI_REPLAY_PARALLELISM_PENALTY", "0.05")
    policy = dict(INITIAL, width=1)
    # Reaching the ceiling on probe 1 of 5 yields area 4/5 and serial penalty 0.05.
    pool = [frozen(tree([100, 0, 0, 0, 0])), frozen(tree([0, 0, 0]))]
    result = rank(policy, pool)
    assert result["scored"] == 1
    assert result["score"] == pytest.approx(0.75)
    assert rank(dict(policy, first=1), pool)["score"] < result["score"]


def test_incumbent_wins_ties():
    w = tree([1, 1, 1])
    w["rankings"] = [
        {"policy": INITIAL, "score": 0.5},
        {"policy": dict(INITIAL, first=2), "score": 0.5},
    ]
    finish(w)
    assert w["next_policy"] == INITIAL
    assert w["selected"] == 1


@pytest.mark.parametrize("budget", range(3, 10))
def test_no_overrun(budget):
    w = start(None)
    while batch := plan(w, budget):
        assert len({n["branch"] for n in batch}) == len(batch)
        w["nodes"].extend(dict(n, score=60) for n in batch)
    assert len(w["nodes"]) == budget
    assert max(n["depth"] for n in w["nodes"]) <= 3


def test_invalid_candidates_do_not_become_best_or_seed_next_round():
    world = tree([0, 0, 0])
    world["rankings"] = [{"policy": INITIAL, "score": -0.05}]
    for node in world["nodes"]:
        node["issues"] = ["missing keyword"]
    finish(world)
    assert world["selected"] is None
    assert not world["improved"]
    assert start(world)["best"] is None
    assert len(world["nodes"]) == 3

    # A valid answer may legitimately receive zero from the model.
    world["nodes"][1]["issues"] = []
    finish(world)
    assert world["selected"] == 2
    assert world["best"] == world["nodes"][1]


def test_no_eligible_answer_preserves_previous_best():
    world = tree([0, 0, 0])
    world["rankings"] = [{"policy": INITIAL, "score": -0.05}]
    old = {"score": 75}
    world["best"] = old
    for node in world["nodes"]:
        node["truncated"] = True
    finish(world)
    assert world["selected"] is None
    assert not world["improved"]
    assert world["best"] is old
