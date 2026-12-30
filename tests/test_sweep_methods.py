"""Sweep methods: the fixes of the sweep-methods audit (OP-*, GG-8, SWP-*).

* NSGA-II (``pareto``) keeps generations of ``population_size`` whatever the
  concurrency (OP-1), and every candidate it evaluates belongs to one, so it
  can be a parent (OP-2).
* Clock times are ordered parameters, by the minute traded (OP-5).
* A multi-objective sweep's Pareto size is current while it runs (OP-4).
* The plan sweeps once the values that are one backtest, e.g. '09:30' and
  '09:31', and says so (SWP-1); it refuses the settings of another mode
  (SWP-3) and a time range given as min/max says to give a values list
  (GG-8). A genetic search capped by ``generations`` plans exactly the trials
  it runs (SWP-4).
* An interrupted adaptive sweep says which seed continues it (SWP-8).

The oracles are independent of the implementation: Optuna's own generation
stamps, a front computed from the stored member runs, the platform double's
submissions.
"""

import asyncio
import json
from collections import Counter

import pytest

from backend import main
from backend.database import Database
from backend.optimizers import pareto
from backend.optimizers.genetic_runner import GeneticOptimizer
from backend.optimizers.manager import OptimizerManager, SweepSpec, SweepValidationError
from backend.optimizers.optuna_runner import OptunaOptimizer
from backend.optimizers.space import ParamSpace
from sweep_fakes import STRATEGY_PARAMS, ParamPlatform, fake_generate, make_batch, make_strategy

MAX = [{"metric": "total_pnl", "direction": "maximize"}]
TWO = [{"metric": "total_pnl", "direction": "maximize"}, {"metric": "max_drawdown_pct", "direction": "minimize"}]
#: Optuna's own record of the NSGA-II generation of a trial.
GENERATION = "NSGAIISampler:generation"


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "methods.db")
    database.initialize()
    yield database
    database.close()


def make_manager(db, platform):
    manager = OptimizerManager(api_client_factory=lambda: platform, db=db)
    manager._generate_code = fake_generate
    return manager


def timed_strategy(db, strategy_id="timed"):
    return make_strategy(db, strategy_id, params={**STRATEGY_PARAMS, "ENTRY_TIME_START": "09:45"})


# ---------------------------------------------------------------------------
# NSGA-II generations (OP-1, OP-2)
# ---------------------------------------------------------------------------


class TwoObjectives:
    """evaluate() double: two conflicting objectives; counts candidates in flight."""

    def __init__(self):
        self.inflight = 0
        self.peak = 0
        self.calls = []

    async def __call__(self, params, meta):
        self.calls.append(dict(params))
        self.inflight += 1
        self.peak = max(self.peak, self.inflight)
        try:
            await asyncio.sleep(0.001)
        finally:
            self.inflight -= 1
        x, y = params["x"], params["y"]
        return [float(x), float(40 - x - (y - 5) ** 2)]


BOTH_MAX = [{"metric": "a", "direction": "maximize"}, {"metric": "b", "direction": "maximize"}]


def evaluated_generations(optimizer):
    """Optuna's generation of every candidate the optimizer evaluated (None: no generation)."""
    trials = optimizer.study.get_trials(deepcopy=False)
    return Counter(trials[row["optuna_trial"]].system_attrs.get(GENERATION) for row in optimizer.results)


@pytest.mark.asyncio
@pytest.mark.parametrize("concurrency", [1, 4, 6, 12])
async def test_nsga2_generations_hold_population_size_at_any_concurrency(concurrency):
    space = ParamSpace({"x": list(range(20)), "y": list(range(10))})
    optimizer = OptunaOptimizer(seed=3, sampler="nsga2", population_size=4)
    evaluate = TwoObjectives()
    await optimizer.optimize(space, BOTH_MAX, 12, evaluate, concurrency=concurrency)
    assert len(evaluate.calls) == 12
    # Three generations of 4, as at concurrency 1: never one random generation of the whole batch.
    assert evaluated_generations(optimizer) == {0: 4, 1: 4, 2: 4}
    # A generation runs through a window of the concurrency, never more than the population.
    assert evaluate.peak == min(concurrency, 4)


@pytest.mark.asyncio
async def test_nsga2_window_runs_a_generation_without_lockstep():
    """With a population above the concurrency, the generation streams through the window."""
    space = ParamSpace({"x": list(range(20)), "y": list(range(10))})
    optimizer = OptunaOptimizer(seed=5, sampler="nsga2", population_size=8)
    started = []
    release = asyncio.Event()

    async def evaluate(params, meta):
        started.append(meta["trial_number"])
        if meta["trial_number"] == 1:
            await release.wait()            # a slow first backtest ...
        elif len(started) == 8:
            release.set()                   # ... while the other slot works through the generation
        await asyncio.sleep(0)
        return [float(params["x"]), float(-params["y"])]

    await asyncio.wait_for(optimizer.optimize(space, BOTH_MAX, 16, evaluate, concurrency=2), 5)
    assert len(started) == 16
    assert evaluated_generations(optimizer) == {0: 8, 1: 8}


@pytest.mark.asyncio
async def test_every_evaluated_nsga2_candidate_belongs_to_a_generation():
    """A small space makes NSGA-II propose known candidates often; their random
    replacements are still members of a generation, and the repeats fill none."""
    space = ParamSpace({"x": list(range(6)), "y": list(range(6))})
    optimizer = OptunaOptimizer(seed=3, sampler="nsga2", population_size=5)
    evaluate = TwoObjectives()
    await optimizer.optimize(space, BOTH_MAX, 30, evaluate, concurrency=1)
    keys = [json.dumps(p, sort_keys=True) for p in evaluate.calls]
    assert len(keys) == 30 and len(set(keys)) == 30
    generations = evaluated_generations(optimizer)
    assert None not in generations
    assert generations == {g: 5 for g in range(6)}
    # The study's completed trials are exactly the evaluated candidates: no repeat is a member.
    complete = [t for t in optimizer.study.get_trials(deepcopy=False) if t.state.name == "COMPLETE"]
    assert len(complete) == 30


def test_pareto_plan_warns_when_the_concurrency_exceeds_the_population(db):
    manager = make_manager(db, ParamPlatform())
    spec = SweepSpec(strategy_ids=[make_strategy(db)], sweep_mode="pareto", objectives=TWO, concurrency=10,
                     grid_params={"SHORT_PUT_DELTA": {"values": [0.1, 0.15, 0.2, 0.25]},
                                  "STOP_LOSS_PCT": {"values": [100, 200, 300]}},
                     optuna_params={"n_trials": 6, "population_size": 3, "seed": 1}).resolved()
    preview = asyncio.run(manager.preview_sweep(manager.plan_sweep(spec), "live"))
    assert any("NSGA-II evaluates one generation of population_size (3) at a time" in w
               and "at most 3 of the sweep's 10 concurrent backtests" in w for w in preview["warnings"])
    one = SweepSpec(**{**spec.to_json(), "concurrency": 3})
    preview = asyncio.run(manager.preview_sweep(manager.plan_sweep(one), "live"))
    assert not any("NSGA-II evaluates one generation" in w for w in preview["warnings"])


# ---------------------------------------------------------------------------
# Clock times are ordered parameters (OP-5)
# ---------------------------------------------------------------------------


def test_clock_times_are_ordered_by_the_minute_traded():
    space = ParamSpace({"ENTRY_TIME_START": ["10:00", "09:45", "15:30", "09:35"],
                        "STRUCTURE": ["put_credit_spread", "iron_condor"]})
    assert space.ordered == {"ENTRY_TIME_START": True, "STRUCTURE": False}
    assert space.values["ENTRY_TIME_START"] == ["09:35", "09:45", "10:00", "15:30"]   # written form kept
    # A text parameter that is not a clock time, or a list that is not all times, stays categorical.
    assert ParamSpace({"ENTRY_TIME_START": ["09:45", "later"]}).ordered["ENTRY_TIME_START"] is False


@pytest.mark.asyncio
async def test_optuna_and_the_ga_see_neighbouring_minutes_as_neighbours():
    space = ParamSpace({"ENTRY_TIME_START": ["09:45", "10:00", "10:15", "10:30", "10:45"], "a": [1, 2]})

    async def evaluate(params, meta):
        return [float(params["a"])]

    optimizer = OptunaOptimizer(seed=1)
    await optimizer.optimize(space, MAX, 4, evaluate)
    names = set(optimizer.study.trials[0].distributions)
    assert "ENTRY_TIME_START__idx" in names and "ENTRY_TIME_START__cat" not in names
    ga = GeneticOptimizer(seed=1)
    moved = {ga._mutate_gene(2, 5, space.ordered["ENTRY_TIME_START"]) for _ in range(50)}
    assert moved <= {1, 3}                                # an ordered gene moves to a neighbouring minute


# ---------------------------------------------------------------------------
# Pareto size while the sweep runs (OP-4)
# ---------------------------------------------------------------------------


def test_pareto_size_is_current_at_every_progress_event(db):
    platform = ParamPlatform(delay=0.001)
    manager = make_manager(db, platform)
    uuid = make_strategy(db)
    spec = SweepSpec(strategy_ids=[uuid], sweep_mode="grid", objectives=TWO,
                     grid_params={"SHORT_PUT_DELTA": {"values": [0.1, 0.15, 0.2, 0.25, 0.3]},
                                  "STOP_LOSS_PCT": {"values": [100, 150, 200, 250]}}).resolved()
    plan = manager.plan_sweep(spec)
    batch = make_batch(db, [uuid], objectives=plan.spec.objectives)
    seen = []

    def check(event):
        if event["type"] != "sweep_progress" or event["batch_id"] != batch:
            return
        rows = db.get_batch_member_runs(batch, status="completed", light=True)
        if rows:
            front = pareto.analyse(rows, plan.spec.objectives).front
            seen.append((len(rows), db.get_sweep_batch(batch)["pareto_size"], len(front)))

    manager.add_listener(check)
    asyncio.run(asyncio.wait_for(manager.execute(batch, plan.spec), 30))
    assert len(seen) == 20
    assert [card for _n, card, _o in seen] == [oracle for _n, _c, oracle in seen], seen
    assert db.get_sweep_batch(batch)["pareto_size"] == seen[-1][2] > 1


# ---------------------------------------------------------------------------
# Values that are one backtest are swept once (SWP-1)
# ---------------------------------------------------------------------------


MODES = [
    ("grid", MAX, {}),
    ("optuna", MAX, {"optuna_params": {"n_trials": 4, "seed": 2}}),
    ("genetic", MAX, {"genetic_params": {"n_trials": 4, "population_size": 2, "seed": 2}}),
    ("pareto", TWO, {"optuna_params": {"n_trials": 4, "population_size": 2, "seed": 2}}),
]


@pytest.mark.parametrize("mode, objectives, settings", MODES, ids=[m for m, _o, _s in MODES])
def test_the_opening_bell_and_the_next_minute_are_swept_once(db, mode, objectives, settings):
    platform = ParamPlatform()
    manager = make_manager(db, platform)
    uuid = timed_strategy(db)
    spec = SweepSpec(strategy_ids=[uuid], sweep_mode=mode, objectives=objectives,
                     grid_params={"ENTRY_TIME_START": {"values": ["09:30", "09:31", "10:00"]},
                                  "SHORT_PUT_DELTA": {"values": [0.1, 0.2]}}, **settings).resolved()
    plan = manager.plan_sweep(spec)
    entry = plan.strategies[0]
    assert entry.space.values["ENTRY_TIME_START"] == ["09:30", "10:00"]
    assert (entry.space.size, entry.budget) == (4, 4)
    note = ("ENTRY_TIME_START: '09:31' is the same backtest as '09:30' (both trade at 09:31), "
            "so only '09:30' is swept.")
    assert plan.notes == [note]
    preview = asyncio.run(manager.preview_sweep(plan, "live"))
    assert note in preview["warnings"]
    row = preview["strategies"][0]
    assert (row["planned"], row["new"], row["duplicates"], row["exact"]) == (4, 4, 0, True)

    batch = make_batch(db, [uuid], mode=mode, objectives=plan.spec.objectives)
    asyncio.run(asyncio.wait_for(manager.execute(batch, plan.spec), 30))
    done = db.get_sweep_batch(batch)
    # Every trial of the budget is a distinct backtest: none is spent on a repeat.
    assert platform.calls == done["completed_count"] == 4 and done["skipped_count"] == 0


def test_a_list_without_twins_is_not_changed(db):
    manager = make_manager(db, ParamPlatform())
    spec = SweepSpec(strategy_ids=[timed_strategy(db)], sweep_mode="grid", objectives=MAX,
                     grid_params={"ENTRY_TIME_START": {"values": ["09:30", "09:45", "9:45 AM"]}}).resolved()
    plan = manager.plan_sweep(spec)
    assert plan.strategies[0].space.values["ENTRY_TIME_START"] == ["09:30", "09:45"]
    assert plan.notes == []          # an exact repeat ('9:45 AM' is '09:45') is no news


@pytest.mark.parametrize("values, kept", [
    (["09:30", "09:31", "09:31"], ["09:30"]),
    (["09:30", "9:31", "09:31", "10:00"], ["09:30", "10:00"]),
    (["09:31", "09:30", "09:30"], ["09:31"]),
])
def test_a_twin_listed_twice_is_reported_once(db, values, kept):
    """A second copy of the dropped value is an exact repeat: the plan names the pair once."""
    manager = make_manager(db, ParamPlatform())
    spec = SweepSpec(strategy_ids=[timed_strategy(db)], sweep_mode="grid", objectives=MAX,
                     grid_params={"ENTRY_TIME_START": {"values": values}}).resolved()
    plan = manager.plan_sweep(spec)
    assert plan.strategies[0].space.values["ENTRY_TIME_START"] == kept
    first, other = (kept[0], "09:31" if kept[0] == "09:30" else "09:30")
    assert plan.notes == [f"ENTRY_TIME_START: '{other}' is the same backtest as '{first}' (both trade at 09:31), "
                          f"so only '{first}' is swept."]


# ---------------------------------------------------------------------------
# Settings of another mode are refused (SWP-3); a time range asks for values (GG-8)
# ---------------------------------------------------------------------------


@pytest.fixture
def live(api, monkeypatch):
    platform = ParamPlatform()
    monkeypatch.setattr(main.app.state, "api_client", platform)
    monkeypatch.setattr(main.app.state, "logged_in", True)
    monkeypatch.setattr(main.optimizer_manager, "_generate_code", fake_generate)
    api.platform = platform
    api.strategy = make_strategy(api.db)
    return api


WRONG_MODE = [
    ("grid", MAX, {"optuna_params": {"n_trials": 3}}, "optuna_params", "'optuna' or 'pareto'"),
    ("grid", MAX, {"genetic_params": {"n_trials": 3}}, "genetic_params", "'genetic'"),
    ("optuna", MAX, {"genetic_params": {"n_trials": 3}}, "genetic_params", "'genetic'"),
    ("genetic", MAX, {"optuna_params": {"n_trials": 3}}, "optuna_params", "'optuna' or 'pareto'"),
    ("pareto", TWO, {"genetic_params": {"population_size": 4}}, "genetic_params", "'genetic'"),
]


@pytest.mark.parametrize("mode, objectives, extra, block, modes", WRONG_MODE,
                         ids=[f"{m}+{b}" for m, _o, _e, b, _s in WRONG_MODE])
def test_settings_for_another_mode_are_refused(live, mode, objectives, extra, block, modes):
    request = {"name": "wrong", "strategy_ids": [live.strategy], "sweep_mode": mode, "objectives": objectives,
               "grid_params": {"SHORT_PUT_DELTA": {"values": [0.1, 0.2, 0.3]}}, "concurrency": 1, **extra}
    for path in ("/api/sweeps/plan", "/api/sweeps"):
        response = live.post(path, json=request)
        assert response.status_code == 422, response.text
        [problem] = [p for p in response.json()["detail"] if p["loc"] == ["body", block]]
        assert f"applies to sweep_mode {modes} only; this sweep is '{mode}'" in problem["msg"]
    assert live.db.list_sweep_batches() == [] and live.platform.calls == 0


def test_the_modes_own_settings_are_still_accepted(live):
    request = {"name": "ok", "strategy_ids": [live.strategy], "sweep_mode": "genetic", "objectives": MAX,
               "grid_params": {"SHORT_PUT_DELTA": {"values": [0.1, 0.2, 0.3]}},
               "genetic_params": {"n_trials": 3, "seed": 1}, "optuna_params": {}}
    assert live.post("/api/sweeps/plan", json=request).status_code == 200


def test_a_time_range_expands_to_session_values(db):
    """Entry-time scan (8eca077): a clock-time parameter sweeps by minutes.

    ``09:30`` is read as ``09:31`` (the opening bell is not traded), so the
    expanded values start there; ``increment`` is minutes.
    """
    manager = make_manager(db, ParamPlatform())
    spec = SweepSpec(strategy_ids=[timed_strategy(db)], sweep_mode="grid", objectives=MAX,
                     grid_params={"ENTRY_TIME_START": {"min": "09:30", "max": "10:00", "increment": 15}})
    plan = manager.plan_sweep(spec.resolved())
    assert plan.strategies[0].space.values["ENTRY_TIME_START"] == ["09:31", "09:46"]
    # An inverted time range is refused, not silently swapped.
    bad = SweepSpec(strategy_ids=[timed_strategy(db)], sweep_mode="grid", objectives=MAX,
                    grid_params={"ENTRY_TIME_START": {"min": "10:00", "max": "09:30", "increment": 15}})
    with pytest.raises(SweepValidationError) as info:
        manager.plan_sweep(bad.resolved())
    assert "min" in str(info.value) and "greater than max" in str(info.value)


# ---------------------------------------------------------------------------
# A generations cap without a population plans the trials it runs (SWP-4)
# ---------------------------------------------------------------------------


def test_generations_without_a_population_plan_the_trials_that_run(db):
    platform = ParamPlatform(delay=0.002)
    manager = make_manager(db, platform)
    uuid = make_strategy(db)
    spec = SweepSpec(strategy_ids=[uuid], sweep_mode="genetic", objectives=MAX,
                     grid_params={"SHORT_PUT_DELTA": {"values": [0.1, 0.15, 0.2, 0.25, 0.3]},
                                  "STOP_LOSS_PCT": {"values": [100, 150, 200, 250]}},
                     genetic_params={"generations": 2, "n_trials": 20, "seed": 1}).resolved()
    plan = manager.plan_sweep(spec)
    # 20 trials allowed; the population is sized from them (20 // 4 = 5): 2 generations x 5.
    assert plan.total_budget == 10 and plan.strategies[0].optimizer_params == {"population_size": 5}
    preview = asyncio.run(manager.preview_sweep(plan, "live"))
    row = preview["strategies"][0]
    assert (row["planned"], row["trials_min"], row["trials_max"], row["new"]) == (10, 10, 10, 10)
    totals = set()
    manager.add_listener(lambda e: totals.add(e["total"]) if e["type"] == "sweep_progress" else None)
    batch = make_batch(db, [uuid], mode="genetic")
    asyncio.run(asyncio.wait_for(manager.execute(batch, plan.spec), 30))
    done = db.get_sweep_batch(batch)
    assert totals == {10}                                   # the card's x / total while it runs
    assert (done["status"], done["completed_count"], done["total_combinations"]) == ("completed", 10, 10)
    assert platform.calls == 10


# ---------------------------------------------------------------------------
# An interrupted adaptive sweep names the seed that continues it (SWP-8)
# ---------------------------------------------------------------------------


def orphan(db, mode, **request):
    batch = db.create_sweep_batch(name="o", strategy_ids=["s"], sweep_mode=mode, objective_metric="total_pnl",
                                  objective_direction="maximize", budget_pct=100, overwrite_existing=False,
                                  concurrency=1, total_combinations=8,
                                  request={"strategy_ids": ["s"], "sweep_mode": mode, "objectives": MAX,
                                           "grid_params": {}, **request})
    db.update_sweep_batch_status(batch, "running")
    return batch


def test_an_interrupted_sweep_says_how_a_rerun_continues_it(db):
    manager = make_manager(db, ParamPlatform())
    optuna = orphan(db, "optuna", optuna_params={"seed": 1234, "n_trials": 8})
    genetic = orphan(db, "genetic", genetic_params={"seed": 77})
    grid = orphan(db, "grid")
    assert sorted(manager.recover_orphans()) == sorted([optuna, genetic, grid])
    message = db.get_sweep_batch(optuna)["error_message"]
    assert "resume it to continue the same search with seed 1234" in message
    assert "Another seed starts a new search" in message
    assert "seed 77" in db.get_sweep_batch(genetic)["error_message"]
    assert db.get_sweep_batch(grid)["error_message"].endswith(
        "resume it to finish it (or run the sweep again); finished candidates are served from cache.")


@pytest.mark.asyncio
async def test_a_shutdown_names_the_seed_of_the_running_search(db):
    gate = asyncio.Event()
    platform = ParamPlatform(gate=gate)
    manager = make_manager(db, platform)
    uuid = make_strategy(db)
    spec = SweepSpec(strategy_ids=[uuid], sweep_mode="optuna", objectives=MAX,
                     grid_params={"SHORT_PUT_DELTA": {"values": [0.1, 0.2, 0.3]}},
                     optuna_params={"n_trials": 3, "seed": 4242})
    batch = make_batch(db, [uuid], mode="optuna")
    task = manager.start_sweep(batch, spec)
    for _ in range(500):
        if platform.calls:
            break
        await asyncio.sleep(0.005)
    await manager.shutdown()
    assert task.done()
    row = db.get_sweep_batch(batch)
    assert row["status"] == "cancelled" and "server shut down" in row["error_message"]
    assert "seed 4242" in row["error_message"]
