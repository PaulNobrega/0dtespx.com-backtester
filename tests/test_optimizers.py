"""Unit tests for backend/optimizers (grid, optuna, genetic managers)."""

import asyncio
import random
from types import SimpleNamespace

import pytest

from backend.optimizers.base import Optimizer
from backend.optimizers.genetic_runner import GeneticOptimizer
from backend.optimizers.grid import GridSearchOptimizer
from backend.optimizers.manager import OptimizerManager


class TestGridOptimizer:
    def test_inherits_optimizer(self):
        opt = GridSearchOptimizer()
        assert isinstance(opt, Optimizer)

    def test_max_trials_override(self):
        opt = GridSearchOptimizer(max_trials=10)
        assert opt.max_trials == 10

    def test_generate_combinations_cartesian_product(self):
        opt = GridSearchOptimizer()
        space = {"a": [1, 2], "b": ["x", "y", "z"]}
        combos = list(opt._generate_combinations(space))
        # 2 * 3 = 6 combinations
        assert len(combos) == 6
        # All unique
        keys = [tuple(sorted(c.items())) for c in combos]
        assert len(set(keys)) == 6

    def test_estimate_combinations(self):
        opt = GridSearchOptimizer()
        space = {"a": [1, 2, 3], "b": [10, 20]}
        # Manually compute product
        total = 3 * 2
        # estimate_total_combinations uses catalog; just verify method exists & returns int
        result = opt.estimate_total_combinations(["fake-id"])
        assert isinstance(result, int)

    @pytest.mark.asyncio
    async def test_cap_limits_sampled_combinations(self, monkeypatch):
        monkeypatch.setattr(GridSearchOptimizer, "MAX_TRIALS_CAP", 5)
        opt = GridSearchOptimizer(
            param_overrides={
                "a": {"values": list(range(10))},
                "b": {"values": list(range(10))},
            },
            override_only=True,
        )
        results = await opt.optimize(["fake-id"], "total_pnl", "maximize", 100, 1)
        assert len(results) == 5
        assert len({tuple(sorted(result["params"].items())) for result in results}) == 5


class TestGeneticOptimizer:
    def test_inherits_optimizer(self):
        opt = GeneticOptimizer()
        assert isinstance(opt, Optimizer)

    def test_default_hyperparams(self):
        opt = GeneticOptimizer()
        assert opt.population_size == 50
        assert opt.generations == 100
        assert opt.crossover_rate == 0.8
        assert opt.mutation_rate == 0.1
        assert opt.elitism_size == 5
        assert opt.tournament_size == 3

    def test_custom_hyperparams(self):
        opt = GeneticOptimizer(
            population_size=10,
            generations=5,
            crossover_rate=0.5,
            mutation_rate=0.2,
            elitism_size=2,
            tournament_size=4,
        )
        assert opt.population_size == 10
        assert opt.generations == 5
        assert opt.crossover_rate == 0.5

    def test_initialize_population_size(self):
        opt = GeneticOptimizer(population_size=7)
        space = {"a": [1, 2, 3], "b": ["x", "y"]}
        pop = opt._initialize_population(space, 7)
        assert len(pop) == 7
        for ind in pop:
            assert set(ind.keys()) == {"a", "b"}
            assert ind["a"] in [1, 2, 3]
            assert ind["b"] in ["x", "y"]

    def test_child_keeps_parameter_shape(self):
        opt = GeneticOptimizer(mutation_rate=1.0)
        space = {"a": [1, 2, 3], "b": ["x", "y"]}
        child = opt._make_child({"a": 1, "b": "x"}, {"a": 2, "b": "y"}, space)
        assert set(child) == set(space)
        assert child["a"] in space["a"]
        assert child["b"] in space["b"]

    def test_tournament_selection_uses_objective_fitness(self):
        opt = GeneticOptimizer(tournament_size=2)
        population = {"low": {"a": 1}, "high": {"a": 2}}
        fitness = {"low": 1.0, "high": 2.0}
        assert opt._tournament_parent(["low", "high"], fitness, population, True) == {"a": 2}
        assert opt._tournament_parent(["low", "high"], fitness, population, False) == {"a": 1}

    @pytest.mark.asyncio
    async def test_optimization_evaluates_unique_candidates(self):
        random.seed(7)
        opt = GeneticOptimizer(
            population_size=4,
            generations=3,
            param_overrides={
                "a": {"values": [1, 2]},
                "b": {"values": ["x", "y"]},
            },
            override_only=True,
        )
        evaluated = []

        async def evaluate(params):
            evaluated.append(params)
            return float(params["a"])

        results = await opt.optimize(
            ["fake-id"], "total_pnl", "maximize", 100, 1, evaluation_callback=evaluate
        )
        assert len(results) == 4
        assert len({tuple(sorted(result["params"].items())) for result in results}) == 4
        assert len(evaluated) == 4
        assert max(result["objective_score"] for result in results) == 2.0


class TestOptunaOptimizer:
    @pytest.mark.asyncio
    async def test_tpe_uses_parameter_ranges_and_objective_feedback(self):
        from backend.optimizers.optuna_runner import OptunaOptimizer

        optimizer = OptunaOptimizer(
            n_trials=4,
            param_overrides={
                "a": {"values": [1, 2]},
                "b": {"values": ["x", "y"]},
            },
            override_only=True,
        )
        evaluated = []
        progress = []

        async def evaluate(params):
            evaluated.append(params)
            return float(params["a"])

        results = await optimizer.optimize(
            ["fake-id"],
            "total_pnl",
            "maximize",
            100,
            1,
            progress_callback=lambda done, total: progress.append((done, total)),
            evaluation_callback=evaluate,
        )
        assert len(results) == 4
        assert len(evaluated) == 4
        assert all(result["status"] == "completed" for result in results)
        assert all(result["params"]["a"] in (1, 2) for result in results)
        assert optimizer.study is not None
        assert all(trial.value is not None for trial in optimizer.study.trials)
        assert progress[-1] == (4, 4)


class _MemorySweepDatabase:
    def __init__(self):
        self.batch = {}
        self.runs = {}

    def update_sweep_batch_status(self, batch_id, status, error_message=None):
        self.batch["status"] = status
        self.batch["error_message"] = error_message

    def set_batch_progress(self, batch_id, **counts):
        self.batch.update(counts)

    def get_strategy(self, strategy_uuid):
        return {
            "strategy_id": "test-strategy",
            "signal_type": "orb",
            "signal_config_json": {"SHORT_PUT_DELTA": 0.1},
        }

    def get_run_by_param_hash(self, param_hash):
        return self.runs.get(param_hash)

    def save_backtest_run(self, **run):
        run["id"] = len(self.runs) + 1
        self.runs[run["param_hash"]] = {
            **run,
            **(run.get("metrics") or {}),
        }
        return run["id"]


class _MemoryPreviewClient:
    def __init__(self):
        self.run_count = 0

    async def preview_strategy(self, source):
        self.run_count += 1
        return SimpleNamespace(source_hash=str(self.run_count))

    async def preview_results(self, source_hash):
        return SimpleNamespace(
            status="completed",
            trades=[],
            metrics={"total_pnl": float(source_hash)},
            daily_pnls=[],
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["grid", "optuna", "genetic"])
async def test_manager_executes_all_optimizer_modes(mode):
    database = _MemorySweepDatabase()
    client = _MemoryPreviewClient()
    manager = OptimizerManager(api_client_factory=lambda: client, db=database)
    await manager.run_sweep(
        batch_id=1,
        strategy_ids=["strategy-row-uuid"],
        sweep_mode=mode,
        objective_metric="total_pnl",
        objective_direction="maximize",
        budget_pct=100,
        overwrite_existing=True,
        concurrency=1,
        optimizer_kwargs={
            "grid_params": {"SHORT_PUT_DELTA": {"values": [0.1, 0.2]}},
            "override_only": True,
        },
    )
    assert database.batch["status"] == "completed"
    assert database.batch["total"] == 2
    assert database.batch["completed"] == 2
    assert database.batch["failed"] == 0
    assert client.run_count == 2
    assert len(database.runs) == 2
    assert all("orb_high" in run["starlark_code"] for run in database.runs.values())


@pytest.mark.asyncio
async def test_mock_runs_are_labelled_and_live_runs_are_not():
    from backend.optimizers.manager import _is_mock_client
    from packages.zerodtespx_api.dtespx_client.mock import MockDteSpxClient

    assert _is_mock_client(MockDteSpxClient()) is True
    assert _is_mock_client(_MemoryPreviewClient()) is False
    assert _is_mock_client(None) is False

    database = _MemorySweepDatabase()
    manager = OptimizerManager(api_client_factory=lambda: MockDteSpxClient(), db=database)
    await manager.run_sweep(
        batch_id=2,
        strategy_ids=["strategy-row-uuid"],
        sweep_mode="grid",
        objective_metric="total_pnl",
        objective_direction="maximize",
        budget_pct=100,
        overwrite_existing=True,
        concurrency=1,
        optimizer_kwargs={
            "grid_params": {"SHORT_PUT_DELTA": {"values": [0.1]}},
            "override_only": True,
        },
    )
    assert all(run.get("data_source") == "mock" for run in database.runs.values())

class _MapHarness(OptimizerManager):
    def __init__(self):
        pass


def test_platform_nlv_maps_to_total_pnl_and_percentages():
    """The platform sends an equity value, not a P&L column.

    Regression: every completed run stored $0 and 0% win rate because nothing
    derived dollars from ``ending_nlv``.
    """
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
    assert abs(out["total_pnl"] - (-1596.48)) < 0.01
    assert out["win_rate"] == pytest.approx(18.33333)
    assert out["cagr_pct"] == pytest.approx(-5.0)
    assert out["final_equity_usd"] == "98403.52"
    assert out["total_commissions"] == "12652"


def test_explicit_total_pnl_is_not_overridden_out_of_nlv():
    m = _MapHarness()
    out = m._map_platform_metrics({"total_pnl": 500.0, "ending_nlv": "100000"})
    assert out["total_pnl"] == 500.0

class TestOptimizerManager:
    def test_create_grid(self):
        mgr = OptimizerManager()
        opt = mgr.create_optimizer("grid")
        assert isinstance(opt, GridSearchOptimizer)

    def test_create_genetic(self):
        mgr = OptimizerManager()
        opt = mgr.create_optimizer("genetic")
        assert isinstance(opt, GeneticOptimizer)

    def test_create_unknown_raises(self):
        mgr = OptimizerManager()
        with pytest.raises(ValueError):
            mgr.create_optimizer("nonexistent_mode")

    def test_param_hash_deterministic(self):
        mgr = OptimizerManager()
        h1 = mgr.calculate_param_hash("s1", "orb", {"a": 1, "b": 2})
        h2 = mgr.calculate_param_hash("s1", "orb", {"b": 2, "a": 1})
        assert h1 == h2

    def test_param_hash_different_for_different_params(self):
        mgr = OptimizerManager()
        h1 = mgr.calculate_param_hash("s1", "orb", {"a": 1})
        h2 = mgr.calculate_param_hash("s1", "orb", {"a": 2})
        assert h1 != h2

    def test_param_hash_includes_strategy_id(self):
        mgr = OptimizerManager()
        h1 = mgr.calculate_param_hash("s1", "orb", {"a": 1})
        h2 = mgr.calculate_param_hash("s2", "orb", {"a": 1})
        assert h1 != h2

    def test_param_hash_length(self):
        mgr = OptimizerManager()
        h = mgr.calculate_param_hash("s1", "orb", {"a": 1})
        assert len(h) == 16
        assert all(c in "0123456789abcdef" for c in h)