"""backend/optimizers/pareto.py: sorting, crowding, robustness, API endpoints."""

import itertools
import math
import random
from decimal import Decimal

import optuna
import pytest

from backend.optimizers import pareto
from backend.optimizers.pareto import (
    analyse,
    crowding_distance,
    dominates,
    non_dominated_sort,
    non_dominated_sort_points,
    oriented,
    pareto_front,
)

MAX_MIN = [{"metric": "total_pnl", "direction": "maximize"},
           {"metric": "max_drawdown_pct", "direction": "minimize"}]


def brute_force_ranks(points):
    """Reference: peel non-dominated sets by definition (O(N^3))."""
    remaining = {i for i, p in enumerate(points) if p is not None}
    ranks = {}
    rank = 0
    while remaining:
        front = {i for i in remaining
                 if not any(dominates(points[j], points[i]) for j in remaining if j != i)}
        for i in front:
            ranks[i] = rank
        remaining -= front
        rank += 1
    return ranks


def ranks_of(fronts):
    return {i: r for r, front in enumerate(fronts) for i in front}


class TestNonDominatedSort:
    @pytest.mark.parametrize("m", [1, 2, 3, 4])
    @pytest.mark.parametrize("seed", range(6))
    def test_agrees_with_brute_force_including_ties_and_duplicates(self, m, seed):
        rng = random.Random(seed * 10 + m)
        # Small integer grid: many ties per objective and exact duplicates.
        points = [tuple(float(rng.randint(0, 5)) for _ in range(m)) for _ in range(60)]
        points += points[:8]  # duplicates
        fronts = non_dominated_sort_points(points)
        assert ranks_of(fronts) == brute_force_ranks(points)
        assert sorted(i for f in fronts for i in f) == list(range(len(points)))

    @pytest.mark.parametrize("m", [2, 3])
    def test_continuous_values(self, m):
        rng = random.Random(m)
        points = [tuple(rng.gauss(0, 1) for _ in range(m)) for _ in range(150)]
        assert ranks_of(non_dominated_sort_points(points)) == brute_force_ranks(points)

    def test_duplicates_share_a_rank_and_never_dominate_each_other(self):
        points = [(1.0, 1.0), (1.0, 1.0), (0.0, 0.0)]
        fronts = non_dominated_sort_points(points)
        assert fronts == [[0, 1], [2]]

    def test_two_objective_ties(self):
        # Equal first objective: the larger second dominates; equal second: larger first dominates.
        points = [(5.0, 1.0), (5.0, 3.0), (4.0, 3.0), (6.0, 0.0)]
        ranks = ranks_of(non_dominated_sort_points(points))
        assert ranks == {1: 0, 3: 0, 0: 1, 2: 1}
        assert ranks == brute_force_ranks(points)

    def test_large_two_objective_batch_is_fast(self):
        import time

        rng = random.Random(3)
        points = [(rng.random(), rng.random()) for _ in range(5000)]
        started = time.perf_counter()
        fronts = non_dominated_sort_points(points)
        assert time.perf_counter() - started < 2.0
        front = set(fronts[0])
        # Spot-check the front by definition.
        for i in list(front)[:20]:
            assert not any(dominates(points[j], points[i]) for j in range(len(points)))

    def test_large_three_objective_single_front_is_fast(self):
        import time

        # 3000 points on one front (x + y + z = 1): the worst case for naive sorts.
        rng = random.Random(4)
        points = []
        for _ in range(3000):
            a, b = sorted((rng.random(), rng.random()))
            points.append((a, b - a, 1 - b))
        started = time.perf_counter()
        fronts = non_dominated_sort_points(points)
        assert time.perf_counter() - started < 5.0
        assert len(fronts) == 1 and len(fronts[0]) == 3000


class TestRobustValues:
    def test_none_nan_and_unparseable_rows_are_excluded(self):
        rows = [
            {"id": 1, "total_pnl": 100, "max_drawdown_pct": 5},
            {"id": 2, "total_pnl": None, "max_drawdown_pct": 1},
            {"id": 3, "total_pnl": float("nan"), "max_drawdown_pct": 1},
            {"id": 4, "total_pnl": "abc", "max_drawdown_pct": 1},
            {"id": 5, "total_pnl": True, "max_drawdown_pct": 1},
            {"id": 6, "max_drawdown_pct": 1},
            {"id": 7, "total_pnl": float("inf"), "max_drawdown_pct": 1},
        ]
        result = analyse(rows, MAX_MIN)
        assert result.excluded == [1, 2, 3, 4, 5, 6]
        assert result.front == [0]
        assert result.ranks == {0: 0}

    def test_decimal_and_numeric_strings_are_read(self):
        rows = [
            {"total_pnl": Decimal("100.50"), "max_drawdown_pct": "5"},
            {"total_pnl": "90", "max_drawdown_pct": Decimal("4.5")},
            {"total_pnl": 80, "max_drawdown_pct": 6},
        ]
        assert oriented(rows[0], MAX_MIN) == (100.5, -5.0)
        front = pareto_front(rows, MAX_MIN)
        assert front == rows[:2]

    def test_mixed_directions(self):
        rows = [
            {"sharpe_ratio": 1.0, "volatility": 10, "total_pnl": 100},
            {"sharpe_ratio": 1.0, "volatility": 12, "total_pnl": 100},   # worse volatility only
            {"sharpe_ratio": 0.5, "volatility": 5, "total_pnl": 50},
        ]
        objectives = [{"metric": "sharpe_ratio", "direction": "maximize"},
                      {"metric": "volatility", "direction": "minimize"},
                      {"metric": "total_pnl", "direction": "maximize"}]
        fronts = non_dominated_sort(rows, objectives)
        assert fronts == [[0, 2], [1]]

    def test_drawdown_magnitude_and_legacy_negative_values(self):
        """OPT-DESIGN-1: minimising max_drawdown must prefer the smaller loss,
        also for a legacy row that stored the drawdown as negative dollars."""
        objectives = [{"metric": "max_drawdown", "direction": "minimize"}]
        rows = [{"max_drawdown": -1500}, {"max_drawdown": 90}, {"max_drawdown": Decimal("-100")}]
        assert pareto.best_index(rows, objectives[0]) == 1
        assert [rows[i] for i in non_dominated_sort(rows, objectives)[0]] == [{"max_drawdown": 90}]
        # A real zero drawdown is a value (the best one), not "missing".
        rows.append({"max_drawdown": 0})
        assert pareto.best_index(rows, objectives[0]) == 3

    def test_objective_parsing(self):
        assert pareto.parse_objectives("total_pnl:max, max_drawdown_pct:minimize") == MAX_MIN
        with pytest.raises(ValueError):
            pareto.parse_objectives("total_pnl")
        with pytest.raises(ValueError):
            pareto.parse_objectives("total_pnl:sideways")


class TestCrowding:
    def test_boundaries_infinite_interior_normalised(self):
        points = [(0.0, 4.0), (1.0, 3.0), (2.0, 1.0), (4.0, 0.0)]
        distance = crowding_distance([0, 1, 2, 3], points)
        assert math.isinf(distance[0]) and math.isinf(distance[3])
        # (2-0)/4 + (4-1)/4 and (4-1)/4 + (3-0)/4
        assert distance[1] == pytest.approx(0.5 + 0.75)
        assert distance[2] == pytest.approx(0.75 + 0.75)

    def test_small_fronts_are_all_boundary(self):
        assert crowding_distance([0, 1], [(1.0, 0.0), (0.0, 1.0)]) == {0: math.inf, 1: math.inf}

    def test_constant_objective_adds_nothing(self):
        points = [(0.0, 1.0), (1.0, 1.0), (2.0, 1.0)]
        distance = crowding_distance([0, 1, 2], points)
        assert distance[1] == pytest.approx(1.0)


def test_agrees_with_optuna_nsga2_best_trials():
    """Our front over the evaluated rows equals Optuna's study.best_trials."""
    optuna.logging.set_verbosity(optuna.logging.WARNING)
    space = {"d": [round(0.05 * i, 2) for i in range(1, 9)], "sl": [100, 150, 200, 250, 300]}

    def evaluate(d, sl):
        return {"total_pnl": 4000 * d + 3 * sl + random.Random(hash((d, sl))).uniform(-50, 50),
                "max_drawdown_pct": 15000 * d * d + 2.0 * sl}

    study = optuna.create_study(directions=["maximize", "minimize"],
                                sampler=optuna.samplers.NSGAIISampler(seed=1, population_size=8))
    rows, seen = [], set()
    for _ in range(40):
        trial = study.ask()
        d = trial.suggest_categorical("d", space["d"])
        sl = trial.suggest_categorical("sl", space["sl"])
        metrics = evaluate(d, sl)
        study.tell(trial, [metrics["total_pnl"], metrics["max_drawdown_pct"]])
        if (d, sl) not in seen:
            seen.add((d, sl))
            rows.append({"d": d, "sl": sl, **metrics})
    optuna_front = {(t.params["d"], t.params["sl"]) for t in study.best_trials}
    ours = {(r["d"], r["sl"]) for r in pareto_front(rows, MAX_MIN)}
    assert ours == optuna_front

    # And against the brute-force front of the full grid, ours is exact too.
    grid = [{"d": d, "sl": sl, **evaluate(d, sl)} for d, sl in itertools.product(space["d"], space["sl"])]
    truth = brute_force_ranks([oriented(r, MAX_MIN) for r in grid])
    assert {(grid[i]["d"], grid[i]["sl"]) for i, r in truth.items() if r == 0} == \
        {(r["d"], r["sl"]) for r in pareto_front(grid, MAX_MIN)}


# ---------------------------------------------------------------------------
# API: /api/sweeps/{id}/pareto and /api/runs?pareto_only=1
# ---------------------------------------------------------------------------


def _seed_batch(db, rows, objectives=MAX_MIN):
    from backend.metrics import compute_run_metrics
    from sweep_fakes import make_batch

    batch_id = make_batch(db, ["s"], objectives=objectives)
    ids = []
    for i, (pnl, dd) in enumerate(rows):
        metrics = compute_run_metrics(platform_metrics={
            "starting_capital": "100000", "total_pnl": str(pnl), "max_drawdown": str(dd / 100)})
        run_id = db.save_backtest_run(
            batch_id=None if i % 2 else batch_id,  # odd rows: produced elsewhere, cached here
            param_hash=f"p{batch_id}-{i}", strategy_id="s", params={"i": i},
            starlark_code="# x", status="completed", metrics=metrics, data_source="live")
        db.link_run_to_batch(batch_id, run_id, cached=bool(i % 2))
        ids.append(run_id)
    return batch_id, ids


def test_pareto_endpoint_uses_membership_and_stored_objectives(api):
    rows = [(100, 5), (90, 4), (80, 6), (120, 9), (90, 4)]  # last duplicates row 1
    batch_id, ids = _seed_batch(api.db, rows)
    failed = api.db.save_backtest_run(batch_id=batch_id, param_hash="bad", strategy_id="s", params={},
                                      starlark_code="", status="failed", error_message="x", data_source="live")
    body = api.get(f"/api/sweeps/{batch_id}/pareto").json()
    assert body["objectives"] == MAX_MIN
    front_ids = [r["id"] for r in body["front"]]
    # Best first by total_pnl: 120/9, 100/5, then the two 90/4 duplicates.
    assert front_ids == [ids[3], ids[0], ids[1], ids[4]]
    assert body["ranks"][str(ids[2])] == 1
    assert str(failed) not in body["ranks"]
    assert body["excluded_count"] == 0 and body["total"] == 5
    assert body["crowding"][str(ids[3])] is None  # boundary point (infinite)

    listed = api.get(f"/api/runs?batch_id={batch_id}&pareto_only=1&sort=id&order=asc").json()
    assert [r["id"] for r in listed["runs"]] == [ids[0], ids[1], ids[3], ids[4]]
    assert listed["total"] == 4

    # Query objectives override the stored ones.
    single = api.get(f"/api/sweeps/{batch_id}/pareto?objectives=max_drawdown_pct:min").json()
    assert {r["id"] for r in single["front"]} == {ids[1], ids[4]}


def test_pareto_endpoint_errors(api):
    batch_id, _ = _seed_batch(api.db, [(1, 1)])
    assert api.get("/api/sweeps/9999/pareto").status_code == 404
    assert api.get(f"/api/sweeps/{batch_id}/pareto?objectives=nope:max").status_code == 422
    assert api.get(f"/api/sweeps/{batch_id}/pareto?objectives=total_pnl").status_code == 422
    assert api.get("/api/runs?pareto_only=1").status_code == 422


def test_pareto_front_updates_after_a_run_is_deleted(api):
    batch_id, ids = _seed_batch(api.db, [(100, 5), (50, 10)])
    assert [r["id"] for r in api.get(f"/api/sweeps/{batch_id}/pareto").json()["front"]] == [ids[0]]
    assert api.delete(f"/api/runs/{ids[0]}").status_code == 200
    assert [r["id"] for r in api.get(f"/api/sweeps/{batch_id}/pareto").json()["front"]] == [ids[1]]
