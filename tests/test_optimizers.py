"""Unit tests for backend/optimizers: ranges, spaces, grid, Optuna, genetic.

Optimizers receive an explicit :class:`ParamSpace` and an async ``evaluate``
returning the objective values (or None for a failed candidate); these tests
drive them with deterministic objective functions so the optimum is known.
"""

import asyncio
import random

import pytest
from optuna.distributions import CategoricalDistribution, IntDistribution
from optuna.trial import TrialState

from backend.optimizers import pareto
from backend.optimizers.base import Optimizer, evaluate_concurrently
from backend.optimizers.genetic_runner import GeneticOptimizer
from backend.optimizers.grid import GridSearchOptimizer, expand_range
from backend.optimizers.manager import OptimizerManager
from backend.optimizers.optuna_runner import OptunaOptimizer
from backend.optimizers.params import budget_from_pct, default_population
from backend.optimizers.space import ParamSpace

MAX = [{"metric": "total_pnl", "direction": "maximize"}]
MIN = [{"metric": "max_drawdown_pct", "direction": "minimize"}]


def recorder(fn, fail=None):
    """evaluate() double: records params, returns [fn(params)] or None."""
    calls = []

    async def evaluate(params, meta):
        calls.append(dict(params))
        if fail and fail(params):
            return None
        return [float(fn(params))]

    evaluate.calls = calls
    return evaluate


def keys(rows):
    return [tuple(sorted(r["params"].items())) for r in rows]


# ---------------------------------------------------------------------------
# Range expansion and spaces
# ---------------------------------------------------------------------------


class TestExpandRange:
    def test_integral_ranges_are_ints(self):
        """OPT-10/OPT-22: a range sweep 10..20 step 5 yields 10, 15, 20 (ints)."""
        values = expand_range("VIX_MIN", {"min": 10, "max": 20, "increment": 5})
        assert values == [10, 15, 20]
        assert all(type(v) is int for v in values)

    def test_float_ranges_have_no_accumulation_error(self):
        assert expand_range("X", {"min": 0.1, "max": 0.3, "increment": 0.1}) == [0.1, 0.2, 0.3]
        values = expand_range("X", {"min": 0.05, "max": 0.4, "increment": 0.05})
        assert values[-1] == 0.4 and len(values) == 8

    def test_explicit_values_win(self):
        assert expand_range("X", {"min": 1, "max": 9, "values": [3, 1]}) == [3, 1]

    @pytest.mark.parametrize("spec, message", [
        ({"min": 5, "max": 1}, "greater than max"),
        ({"min": 5}, "needs both min and max"),
        ({"max": 5}, "needs both min and max"),
        ({"min": 0, "max": 1, "increment": 0}, "greater than zero"),
        ({"min": 0, "max": 2, "increment": 0.0001}, "at most"),
        ({"values": []}, "empty"),
        ({"values": "1,2"}, "must be a list"),
        ("1..2", "must be an object"),
    ])
    def test_invalid_ranges_raise_instead_of_being_dropped(self, spec, message):
        with pytest.raises(ValueError, match=message):
            expand_range("X", spec)


class TestParamSpace:
    def test_numbers_are_canonical_sorted_and_deduplicated(self):
        space = ParamSpace({"a": [3, 1.0, 1, 2.0000000000001], "b": ["x", "y", "x"]})
        assert space.values == {"a": [1, 2, 3], "b": ["x", "y"]}
        assert space.ordered == {"a": True, "b": False}
        assert space.size == 6

    def test_linear_addressing_round_trips(self):
        space = ParamSpace({"a": [1, 2, 3], "b": ["x", "y"], "c": [[1], [2]]})
        seen = set()
        for linear in range(space.size):
            idx = space.unravel(linear)
            assert space.ravel(idx) == linear
            params = space.params_at(idx)
            assert space.indices_of(params) == idx
            seen.add(space.key(params))
        assert len(seen) == space.size == len(list(space.iter_all()))

    def test_sampling_huge_spaces_without_materialising(self):
        space = ParamSpace({f"p{i}": list(range(100)) for i in range(8)})  # 1e16 candidates
        sample = space.sample(random.Random(1), 500)
        assert len({space.key(p) for p in sample}) == 500

    def test_random_unseen_exhausts(self):
        space = ParamSpace({"a": [1, 2]})
        rng = random.Random(0)
        seen = {space.key({"a": 1})}
        assert space.random_unseen(rng, seen) == {"a": 2}
        seen.add(space.key({"a": 2}))
        assert space.random_unseen(rng, seen) is None


def test_budget_rounding_is_shared():
    """OPT-20: one rounding rule (floor, at least one) for every mode."""
    assert budget_from_pct(6, 34) == 2
    assert budget_from_pct(6, 100) == 6
    assert budget_from_pct(6, 1) == 1
    assert budget_from_pct(1000, 12.5) == 125
    assert default_population(40) == 10 and default_population(3) == 2 and default_population(1000) == 50


@pytest.mark.asyncio
async def test_evaluate_concurrently_bounds_parallelism_and_keeps_order():
    inflight = peak = 0

    async def evaluate(params, meta):
        nonlocal inflight, peak
        inflight += 1
        peak = max(peak, inflight)
        await asyncio.sleep(0.01 * (5 - params["i"] % 5))
        inflight -= 1
        return [params["i"]]

    items = [({"i": i}, {}) for i in range(10)]
    assert await evaluate_concurrently(evaluate, items, 3) == [[i] for i in range(10)]
    assert peak == 3


# ---------------------------------------------------------------------------
# Grid
# ---------------------------------------------------------------------------


class TestGrid:
    def test_inherits_optimizer(self):
        assert isinstance(GridSearchOptimizer(), Optimizer)

    def test_counting_helpers_for_older_callers_match_the_sweep_expansion(self):
        # The UI tests count combinations through these; they must agree with
        # expand_range, which the sweep itself uses.
        grid_params = {"STOP_LOSS_PCT": {"min": 250, "max": 290, "increment": 20},
                       "SHORT_PUT_DELTA": {"values": [0.1, 0.2]},
                       "DAYS_OF_WEEK": {"values": ["MW", "MTWRF"]}}
        grid = GridSearchOptimizer(param_overrides=grid_params, override_only=True)
        assert grid.estimate_total_combinations([]) == 3 * 2 * 2
        assert GridSearchOptimizer().estimate_total_combinations() == 0
        for spec in ({"min": 0.1, "max": 0.3, "increment": 0.07}, {"min": 100, "max": 2000, "increment": 300}):
            assert grid._values_for_param("X", {}, spec) == expand_range("X", spec)
        assert grid._values_for_param("X", {}, {"min": 100, "max": 50, "increment": 1}) == []
        with pytest.raises(ValueError, match="no longer supported"):
            GridSearchOptimizer(override_only=False)

    @pytest.mark.asyncio
    async def test_full_grid_in_order(self):
        space = ParamSpace({"a": [1, 2], "b": ["x", "y", "z"]})
        evaluate = recorder(lambda p: p["a"])
        progress = []
        rows = await GridSearchOptimizer().optimize(space, MAX, 100, evaluate,
                                                    progress_callback=lambda d, t: progress.append((d, t)))
        assert len(rows) == 6 and len(set(keys(rows))) == 6
        assert [r["trial_number"] for r in rows] == list(range(1, 7))
        assert progress[-1] == (6, 6)

    @pytest.mark.asyncio
    async def test_budget_samples_unique_candidates_reproducibly(self):
        space = ParamSpace({"a": list(range(10)), "b": list(range(10))})
        first = await GridSearchOptimizer(seed=3).optimize(space, MAX, 7, recorder(lambda p: 0))
        again = await GridSearchOptimizer(seed=3).optimize(space, MAX, 7, recorder(lambda p: 0))
        assert len(first) == 7 and len(set(keys(first))) == 7
        assert keys(first) == keys(again)

    @pytest.mark.asyncio
    async def test_concurrency_runs_candidates_in_parallel(self):
        inflight = peak = 0

        async def evaluate(params, meta):
            nonlocal inflight, peak
            inflight += 1
            peak = max(peak, inflight)
            await asyncio.sleep(0.01)
            inflight -= 1
            return [1.0]

        space = ParamSpace({"a": list(range(8))})
        rows = await GridSearchOptimizer().optimize(space, MAX, 8, evaluate, concurrency=4)
        assert len(rows) == 8 and peak == 4

    @pytest.mark.asyncio
    async def test_cancel_stops_before_next_candidate(self):
        cancel = asyncio.Event()

        async def evaluate(params, meta):
            if params["a"] == 2:
                cancel.set()
            return [1.0]

        rows = await GridSearchOptimizer().optimize(ParamSpace({"a": list(range(10))}), MAX, 10, evaluate,
                                                    cancel_event=cancel)
        assert [r["params"]["a"] for r in rows] == [0, 1, 2]


# ---------------------------------------------------------------------------
# Optuna
# ---------------------------------------------------------------------------


class TestOptuna:
    @pytest.mark.asyncio
    async def test_numeric_ranges_are_ordered_distributions(self):
        """OPT-M2: numbers are sampled as an ordered integer index, not categories."""
        space = ParamSpace({"delta": [0.1, 0.2, 0.3], "dow": [["Monday"], ["Friday"]], "fixed": [5]})
        optimizer = OptunaOptimizer(seed=1)
        rows = await optimizer.optimize(space, MAX, 4, recorder(lambda p: p["delta"]))
        assert len(rows) == 4
        dists = optimizer.study.trials[0].distributions
        assert isinstance(dists["delta__idx"], IntDistribution)
        assert (dists["delta__idx"].low, dists["delta__idx"].high) == (0, 2)
        assert isinstance(dists["dow__cat"], CategoricalDistribution)
        assert "fixed__idx" not in dists and all(r["params"]["fixed"] == 5 for r in rows)

    @pytest.mark.asyncio
    async def test_seeded_runs_are_reproducible(self):
        """OPT-20: the sampler and the replacement RNG share the seed."""
        space = ParamSpace({"a": list(range(6)), "b": list(range(6))})
        random.seed(1)
        first = await OptunaOptimizer(seed=7).optimize(space, MAX, 20, recorder(lambda p: p["a"] - p["b"]))
        random.seed(2)  # the global RNG must not matter
        again = await OptunaOptimizer(seed=7).optimize(space, MAX, 20, recorder(lambda p: p["a"] - p["b"]))
        assert keys(first) == keys(again)
        assert len(set(keys(first))) == 20  # distinct candidates only

    @pytest.mark.asyncio
    async def test_failed_trials_are_told_as_fail(self):
        space = ParamSpace({"a": list(range(8))})
        optimizer = OptunaOptimizer(seed=0)
        rows = await optimizer.optimize(space, MAX, 8, recorder(lambda p: p["a"], fail=lambda p: p["a"] % 2))
        failed = [r for r in rows if r["status"] == "failed"]
        assert failed and all(r["objective_score"] is None for r in failed)
        states = {t.state for t in optimizer.study.trials}
        assert TrialState.FAIL in states
        assert all(t.value is None for t in optimizer.study.trials if t.state == TrialState.FAIL)
        assert len(rows) == 8  # the small space is exhausted exactly once each

    @pytest.mark.asyncio
    @pytest.mark.parametrize("objectives, target", [(MAX, (5, 0)), (MIN, (0, 5))])
    async def test_direction_is_respected(self, objectives, target):
        space = ParamSpace({"a": list(range(6)), "b": list(range(6))})
        rows = await OptunaOptimizer(seed=3).optimize(space, objectives, 36, recorder(lambda p: p["a"] - p["b"]))
        best = (max if objectives is MAX else min)(rows, key=lambda r: r["values"][0])
        assert (best["params"]["a"], best["params"]["b"]) == target

    @pytest.mark.asyncio
    async def test_tpe_beats_random_on_a_smooth_ordered_objective(self):
        """With an ordinal encoding TPE concentrates near the optimum."""
        space = ParamSpace({"x": list(range(40)), "y": list(range(40))})

        def score(p):
            return -((p["x"] - 31) ** 2 + (p["y"] - 9) ** 2)

        hits = 0
        for seed in range(5):
            rows = await OptunaOptimizer(seed=seed).optimize(space, MAX, 60, recorder(score))
            hits += max(r["values"][0] for r in rows) >= -8
        assert hits >= 4

    @pytest.mark.asyncio
    async def test_nsga2_front_matches_pareto_module(self):
        space = ParamSpace({"d": [round(0.05 * i, 2) for i in range(1, 9)], "sl": [100, 150, 200, 250, 300]})
        objectives = [{"metric": "total_pnl", "direction": "maximize"},
                      {"metric": "max_drawdown_pct", "direction": "minimize"}]

        async def evaluate(params, meta):
            d, sl = params["d"], params["sl"]
            return [4000 * d + 3 * sl, 15000 * d * d + 2 * sl]

        optimizer = OptunaOptimizer(seed=1, sampler="nsga2", population_size=8)
        rows = await optimizer.optimize(space, objectives, 32, evaluate)
        assert len(rows) == 32 and len(set(keys(rows))) == 32
        values = [r["values"] for r in rows]
        ours = {keys([rows[i]])[0] for i in pareto.non_dominated_sort_points(
            [pareto.orient(v, objectives) for v in values])[0]}
        trials = {t.number: t for t in optimizer.study.trials}
        theirs = {tuple(sorted(r["params"].items())) for r in rows if r["optuna_trial"] in
                  set(optimizer.front_trial_numbers)}
        assert ours == theirs
        assert trials  # study populated

    @pytest.mark.asyncio
    async def test_timeout_uses_the_supplied_clock(self):
        now = [0.0]

        async def evaluate(params, meta):
            now[0] += 10
            return [1.0]

        rows = await OptunaOptimizer(seed=0, timeout_s=25, clock=lambda: now[0]).optimize(
            ParamSpace({"a": list(range(50))}), MAX, 50, evaluate)
        assert len(rows) == 3


# ---------------------------------------------------------------------------
# Genetic
# ---------------------------------------------------------------------------


class TestGenetic:
    def test_inherits_optimizer(self):
        assert isinstance(GeneticOptimizer(), Optimizer)

    @pytest.mark.asyncio
    async def test_elitism_at_or_above_population_does_not_stop_after_generation_one(self):
        """OPT-11: elitism is clamped below the population and every generation
        breeds new candidates."""
        space = ParamSpace({"a": list(range(8)), "b": list(range(8))})
        optimizer = GeneticOptimizer(population_size=4, generations=5, elitism_size=5, seed=1)
        rows = await optimizer.optimize(space, MAX, 20, recorder(lambda p: p["a"] + p["b"]))
        assert len(rows) == 20 and len(set(keys(rows))) == 20
        assert optimizer.elitism_size == 3
        assert sorted({r["generation"] for r in rows}) == [1, 2, 3, 4, 5]

    @pytest.mark.asyncio
    async def test_small_budget_still_evolves(self):
        """With the default population sized from the budget, 40 trials run
        several generations instead of one random sample."""
        space = ParamSpace({"a": list(range(20)), "b": list(range(20))})
        optimizer = GeneticOptimizer(seed=2)
        rows = await optimizer.optimize(space, MAX, 40, recorder(lambda p: p["a"]))
        assert optimizer.population_size == 10
        assert max(r["generation"] for r in rows) == 4

    @pytest.mark.asyncio
    async def test_seeded_and_independent_of_global_random(self):
        space = ParamSpace({"a": list(range(10)), "b": list(range(10))})
        random.seed(1)
        first = await GeneticOptimizer(seed=9).optimize(space, MAX, 30, recorder(lambda p: p["a"] * p["b"]))
        random.seed(2)
        again = await GeneticOptimizer(seed=9).optimize(space, MAX, 30, recorder(lambda p: p["a"] * p["b"]))
        assert keys(first) == keys(again)

    @pytest.mark.asyncio
    async def test_failed_candidates_have_no_sentinel_score(self):
        """OPT-21: failures keep objective_score None and rank last."""
        space = ParamSpace({"a": list(range(10))})
        rows = await GeneticOptimizer(seed=0, population_size=4).optimize(
            space, MAX, 10, recorder(lambda p: p["a"], fail=lambda p: p["a"] > 6))
        failed = [r for r in rows if r["status"] == "failed"]
        assert failed and all(r["objective_score"] is None and r["values"] is None for r in failed)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("objectives, target", [(MAX, 15), (MIN, 0)])
    async def test_direction_is_respected(self, objectives, target):
        space = ParamSpace({"a": list(range(16)), "b": list(range(16))})
        found = []
        for seed in range(4):
            rows = await GeneticOptimizer(seed=seed, population_size=8).optimize(
                space, objectives, 64, recorder(lambda p: p["a"] + p["b"] / 100))
            best = (max if objectives is MAX else min)(rows, key=lambda r: r["values"][0])
            found.append(best["params"]["a"])
        assert found.count(target) >= 3

    def test_tournament_prefers_better_rank(self):
        optimizer = GeneticOptimizer(tournament_size=2, seed=0)
        order = optimizer._rank_keys([(0,), (1,)], {(0,): [1.0], (1,): [2.0]}, MAX)
        assert optimizer._tournament([(0,), (1,)], order) == (1,)
        order = optimizer._rank_keys([(0,), (1,)], {(0,): [1.0], (1,): [2.0]}, MIN)
        assert optimizer._tournament([(0,), (1,)], order) == (0,)
        order = optimizer._rank_keys([(0,), (1,)], {(0,): None, (1,): [-5.0]}, MAX)
        assert optimizer._tournament([(0,), (1,)], order) == (1,)

    def test_ordered_mutation_moves_to_a_neighbour(self):
        optimizer = GeneticOptimizer(seed=0)
        moves = {optimizer._mutate_gene(10, 20, True) for _ in range(200)}
        assert moves <= {8, 9, 11, 12} and moves  # a neighbour, never the same value
        cat = {optimizer._mutate_gene(1, 3, False) for _ in range(100)}
        assert cat == {0, 2}

    @pytest.mark.asyncio
    async def test_multi_objective_ranking(self):
        space = ParamSpace({"d": list(range(10)), "s": list(range(10))})
        objectives = [{"metric": "total_pnl", "direction": "maximize"},
                      {"metric": "max_drawdown_pct", "direction": "minimize"}]

        async def evaluate(params, meta):
            return [params["d"] + params["s"], params["d"] ** 2 + params["s"]]

        rows = await GeneticOptimizer(seed=5, population_size=6).optimize(space, objectives, 36, evaluate)
        assert len(set(keys(rows))) == 36
        front = pareto.non_dominated_sort_points([pareto.orient(r["values"], objectives) for r in rows])[0]
        assert front  # a non-empty front was explored


# ---------------------------------------------------------------------------
# Manager helpers
# ---------------------------------------------------------------------------


class _MapHarness(OptimizerManager):
    def __init__(self):
        pass


def test_platform_nlv_maps_to_total_pnl_and_percentages():
    """The platform sends an equity value, not a P&L column.

    Regression: every completed run stored $0 and 0% win rate because nothing
    derived dollars from ``ending_nlv``. The mapping is explicit (no raw-key
    passthrough), exact Decimal, and converts fractions to percent once.
    """
    from decimal import Decimal

    m = _MapHarness()
    out = m._map_platform_metrics({
        "starting_capital": "100000",
        "ending_nlv": "98403.52",
        "win_rate": "0.1833333",
        "total_return": "-0.0159648",
        "cagr": "-0.05",
        "max_drawdown_amount": "-1800",
        "fees": "12652",
    })
    assert out["total_pnl"] == Decimal("-1596.48")
    assert out["win_rate"] == pytest.approx(18.33333)
    assert out["cagr_pct"] == pytest.approx(-5.0)
    assert out["final_equity"] == Decimal("98403.52")
    assert out["total_commissions"] == Decimal("12652")
    assert out["max_drawdown"] == Decimal("1800")
    assert "ending_nlv" not in out and "max_drawdown_frac" not in out


def test_platform_drawdown_fraction_never_lands_in_dollar_column():
    """OPT-19 / MET-2: both drawdown keys present."""
    from decimal import Decimal

    out = _MapHarness()._map_platform_metrics({
        "starting_capital": "100000", "ending_nlv": "96900",
        "max_drawdown": "-0.031", "max_drawdown_amount": "-3100",
    })
    assert out["max_drawdown"] == Decimal("3100")
    assert out["max_drawdown_pct"] == pytest.approx(3.1)


def test_explicit_total_pnl_is_not_overridden_out_of_nlv():
    m = _MapHarness()
    out = m._map_platform_metrics({"total_pnl": 500.0, "ending_nlv": "100000"})
    assert float(out["total_pnl"]) == 500.0


class _NoDatabase:
    def __getattr__(self, name):
        raise AssertionError(f"unexpected database use ({name})")


class TestOptimizerManager:
    @pytest.mark.parametrize("mode, cls", [("grid", GridSearchOptimizer), ("optuna", OptunaOptimizer),
                                           ("pareto", OptunaOptimizer), ("genetic", GeneticOptimizer)])
    def test_create(self, mode, cls):
        opt = OptimizerManager(db=_NoDatabase()).create_optimizer(mode, seed=1, population_size=4)
        assert isinstance(opt, cls)
        if mode == "pareto":
            assert opt.sampler_name == "nsga2" and opt.population_size == 4
        if mode == "optuna":
            assert opt.sampler_name == "tpe" and opt.population_size is None

    def test_create_unknown_raises(self):
        with pytest.raises(ValueError):
            OptimizerManager(db=_NoDatabase()).create_optimizer("nonexistent_mode")

    def test_param_hash_deterministic_and_sensitive(self):
        mgr = OptimizerManager(db=_NoDatabase())
        assert mgr.calculate_param_hash("s1", "orb", {"a": 1, "b": 2}) == \
            mgr.calculate_param_hash("s1", "orb", {"b": 2, "a": 1})
        assert mgr.calculate_param_hash("s1", "orb", {"a": 1}) != mgr.calculate_param_hash("s1", "orb", {"a": 2})
        assert mgr.calculate_param_hash("s1", "orb", {"a": 1}) != mgr.calculate_param_hash("s2", "orb", {"a": 1})
        h = mgr.calculate_param_hash("s1", "orb", {"a": 1})
        assert len(h) == 16 and all(c in "0123456789abcdef" for c in h)
