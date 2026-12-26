"""Same-identity candidates, concurrency and the counts a sweep reports.

The platform reads the opening-bell minute '09:30' as '09:31', so a sweep over
both values holds pairs of candidates that are one backtest (one run
identity). Whatever the concurrency, each identity is backtested once, a
repeat is reported as skipped (or as failed when it repeats a failure), and
the plan preview's counts contain what the launch then does.

The oracle is independent of the implementation: :func:`twin_generate` writes
'09:30' as '09:31' (like the real generator), the expected counts are the
number of distinct (minute, delta) pairs, and the platform double records
every submission.

The plan itself folds swept values that are one backtest ('09:30' is swept
once; see test_sweep_methods.py), so through POST /api/sweeps one strategy's
space no longer holds twins. The ``twins_in_the_space`` fixture keeps both
values here, to test the defence behind that fold: whatever brings two
candidates of one identity into a sweep (two strategy rows sharing a
strategy_id, or a space built another way), each identity is backtested once
and counted consistently.

Also here: the optimizers keep every concurrency slot busy (a slow backtest
does not hold back the next candidates), and a genetic search with a
population and one generation is refused with the lever that works.
"""

import asyncio
from collections import Counter

import pytest

from backend.database import Database
from backend.optimizers.genetic_runner import GeneticOptimizer
from backend.optimizers.grid import GridSearchOptimizer
from backend.optimizers import manager as manager_module
from backend.optimizers.manager import OptimizerManager, SweepSpec, SweepValidationError
from backend.optimizers.space import ParamSpace
from sweep_fakes import STRATEGY_PARAMS, ParamPlatform, fake_generate, make_batch, make_strategy

MAX = [{"metric": "total_pnl", "direction": "maximize"}]
TWINS = ["09:30", "09:31"]


def minute(value):
    """The minute the platform trades for an entry time (the opening bell is 09:31)."""
    return "09:31" if value == "09:30" else value


def twin_generate(strategy_id, signal_type, params):
    """Generator double that, like the real one, writes 09:30 as 09:31."""
    folded = dict(params)
    if "ENTRY_TIME_START" in folded:
        folded["ENTRY_TIME_START"] = minute(folded["ENTRY_TIME_START"])
    return fake_generate(strategy_id, signal_type, folded)


@pytest.fixture(autouse=True)
def twins_in_the_space(monkeypatch):
    """Keep '09:30' and '09:31' as two candidates (the plan would sweep them once)."""
    monkeypatch.setattr(manager_module, "fold_same_backtest", lambda name, values: (list(values), []))


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "dups.db")
    database.initialize()
    yield database
    database.close()


def strategy(db):
    return make_strategy(db, "twins", params={**STRATEGY_PARAMS, "ENTRY_TIME_START": "09:45"})


def make_manager(db, platform):
    manager = OptimizerManager(api_client_factory=lambda: platform, db=db)
    manager._generate_code = twin_generate
    return manager


def launch(db, manager, spec, timeout=30):
    """Preview, then execute like POST /api/sweeps; returns (preview row, batch row)."""
    spec = spec.resolved()
    plan = manager.plan_sweep(spec)
    preview = asyncio.run(manager.preview_sweep(plan, "live"))
    batch = make_batch(db, spec.strategy_ids, mode=spec.sweep_mode, objectives=plan.spec.objectives,
                       concurrency=spec.concurrency)
    asyncio.run(asyncio.wait_for(manager.execute(batch, plan.spec), timeout))
    return preview["strategies"][0], db.get_sweep_batch(batch)


def identities(platform):
    """How often each identity (traded minute, delta) was submitted."""
    return Counter((minute(p["ENTRY_TIME_START"]), p["SHORT_PUT_DELTA"]) for p in platform.submitted_params())


def twin_spec(uuid, mode, deltas, concurrency, **kwargs):
    return SweepSpec(strategy_ids=[uuid], sweep_mode=mode, objectives=MAX, concurrency=concurrency,
                     grid_params={"ENTRY_TIME_START": {"values": TWINS},
                                  "SHORT_PUT_DELTA": {"values": list(deltas)}}, **kwargs)


# ---------------------------------------------------------------------------
# One backtest per identity at any concurrency (GG-1)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("concurrency", [1, 4])
def test_grid_twins_are_backtested_once_at_any_concurrency(db, concurrency):
    platform = ParamPlatform(delay=0.02)
    deltas = [0.1, 0.2]
    preview, batch = launch(db, make_manager(db, platform), twin_spec(strategy(db), "grid", deltas, concurrency))
    assert (preview["new"], preview["duplicates"]) == (2, 2)
    assert identities(platform) == {("09:31", d): 1 for d in deltas}
    assert (batch["status"], batch["completed_count"], batch["skipped_count"], batch["failed_count"]) == (
        "completed", 2, 2, 0)
    assert len(db.get_batch_member_runs(batch["id"], light=True)) == batch["completed_count"] == 2


@pytest.mark.parametrize("concurrency", [1, 3])
def test_genetic_twins_are_backtested_once_at_any_concurrency(db, concurrency):
    platform = ParamPlatform(delay=0.02)
    deltas = [0.1, 0.15, 0.2, 0.25, 0.3]
    spec = twin_spec(strategy(db), "genetic", deltas, concurrency, genetic_params={"population_size": 4, "seed": 3})
    _, batch = launch(db, make_manager(db, platform), spec)
    assert identities(platform) == {("09:31", d): 1 for d in deltas}
    assert (batch["completed_count"], batch["skipped_count"]) == (5, 5)
    assert len(db.get_batch_member_runs(batch["id"], light=True)) == 5


@pytest.mark.asyncio
async def test_cancel_while_a_repeat_waits_for_its_twin(db):
    gate = asyncio.Event()
    platform = ParamPlatform(gate=gate)
    manager = make_manager(db, platform)
    uuid = strategy(db)
    batch = make_batch(db, [uuid], concurrency=2)
    spec = SweepSpec(strategy_ids=[uuid], sweep_mode="grid", objectives=MAX, concurrency=2,
                     grid_params={"ENTRY_TIME_START": {"values": TWINS}})
    task = manager.start_sweep(batch, spec)
    for _ in range(500):
        if platform.inflight == 1:
            break
        await asyncio.sleep(0.005)
    await asyncio.sleep(0.05)
    assert platform.calls == 1                      # the twin waits instead of submitting

    await manager.cancel_sweep(batch)
    assert task.done()
    row = db.get_sweep_batch(batch)
    assert row["status"] == "cancelled" and platform.abandoned == ["h1"]
    assert (row["completed_count"], row["skipped_count"], row["failed_count"]) == (0, 0, 0)
    assert platform.calls == 1


# ---------------------------------------------------------------------------
# A repeat of a failure is a failure, not a cache hit (GG-3)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("concurrency", [1, 4])
def test_all_failed_sweep_with_a_repeated_failure_is_failed(db, concurrency):
    platform = ParamPlatform(fail_when=lambda p: True, delay=0.02)
    spec = SweepSpec(strategy_ids=[strategy(db)], sweep_mode="grid", objectives=MAX, concurrency=concurrency,
                     grid_params={"ENTRY_TIME_START": {"values": TWINS}})
    _, batch = launch(db, make_manager(db, platform), spec)
    assert platform.calls == 1                      # the repeat is still not billed
    assert (batch["completed_count"], batch["skipped_count"], batch["failed_count"]) == (0, 0, 2)
    assert batch["status"] == "failed"
    assert batch["error_message"].startswith("All 2 candidate(s) failed. Most common error (2x):")
    assert batch["best_run_id"] is None


def clone_strategy(db, uuid, new_uuid):
    """A second strategies row with the same strategy_id (legacy data can hold one)."""
    row = dict(db.conn.execute("SELECT * FROM strategies WHERE id = ?", (uuid,)).fetchone())
    row["id"] = new_uuid
    db.conn.execute(f"INSERT INTO strategies ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                    list(row.values()))
    db.conn.commit()
    return new_uuid


@pytest.mark.parametrize("concurrency", [1, 4])
def test_a_failure_repeated_by_a_twin_strategy_row_fails_the_sweep(db, concurrency):
    """The route to a repeat that remains with the plan's fold: two rows, one strategy_id."""
    platform = ParamPlatform(fail_when=lambda p: True, delay=0.02)
    uuid = make_strategy(db, "row-twin")
    twin = clone_strategy(db, uuid, "row-twin-copy")
    spec = SweepSpec(strategy_ids=[uuid, twin], sweep_mode="grid", objectives=MAX, concurrency=concurrency,
                     grid_params={"SHORT_PUT_DELTA": {"values": [0.1, 0.2]}})
    plan = make_manager(db, platform).plan_sweep(spec.resolved())
    batch = make_batch(db, [uuid, twin], concurrency=concurrency)
    asyncio.run(asyncio.wait_for(make_manager(db, platform).execute(batch, plan.spec), 30))
    row = db.get_sweep_batch(batch)
    assert platform.calls == 2                      # each identity once, never retried by the twin
    assert (row["status"], row["completed_count"], row["skipped_count"], row["failed_count"]) == (
        "failed", 0, 0, 4)
    assert row["error_message"].startswith("All 4 candidate(s) failed. Most common error (4x):")


@pytest.mark.parametrize("concurrency", [1, 4])
def test_a_grid_plan_counts_a_repeated_refusal_as_the_run_does(db, concurrency):
    """A repeat of a candidate the definition validator refuses is recorded failed (GG-3), so
    the grid plan counts it invalid, not as a duplicate served from the first: the plan's
    new / cached + duplicates / invalid totals are the run's completed / skipped / failed."""
    platform = ParamPlatform(delay=0.02)
    uuid = make_strategy(db, "row-twin", params={**STRATEGY_PARAMS, "SHORT_DELTA_STOP": 0.5})
    twin = clone_strategy(db, uuid, "row-twin-copy")
    spec = SweepSpec(strategy_ids=[uuid, twin], sweep_mode="grid", objectives=MAX, concurrency=concurrency,
                     grid_params={"SHORT_DELTA_STOP": {"values": [0.05, 0.6]}}).resolved()
    manager = make_manager(db, platform)
    plan = manager.plan_sweep(spec)
    preview = asyncio.run(manager.preview_sweep(plan, "live"))
    rows = [(r["new"], r["cached"], r["invalid"], r["duplicates"]) for r in preview["strategies"]]
    assert rows == [(1, 0, 1, 0), (0, 0, 1, 1)], rows
    batch = make_batch(db, [uuid, twin], concurrency=concurrency)
    asyncio.run(asyncio.wait_for(manager.execute(batch, plan.spec), 30))
    row = db.get_sweep_batch(batch)
    assert platform.calls == 1
    total = lambda i: sum(r[i] for r in rows)  # noqa: E731
    assert (row["completed_count"], row["skipped_count"], row["failed_count"]) == (
        total(0), total(1) + total(3), total(2)) == (1, 1, 2)


@pytest.mark.parametrize("concurrency", [1, 4])
def test_repeats_count_as_their_original(db, concurrency):
    platform = ParamPlatform(fail_when=lambda p: p["SHORT_PUT_DELTA"] == 0.1, delay=0.02)
    _, batch = launch(db, make_manager(db, platform), twin_spec(strategy(db), "grid", [0.1, 0.2], concurrency))
    assert platform.calls == 2
    assert (batch["status"], batch["completed_count"], batch["skipped_count"], batch["failed_count"]) == (
        "completed", 1, 1, 2)


# ---------------------------------------------------------------------------
# The adaptive preview counts repeats within one strategy (GG-4)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode,params", [
    ("genetic", {"genetic_params": {"population_size": 3, "seed": 3}}),
    ("optuna", {"optuna_params": {"seed": 3}}),
])
def test_adaptive_preview_over_the_whole_space_counts_repeats_exactly(db, mode, params):
    platform = ParamPlatform()
    deltas = [0.1, 0.15, 0.2, 0.25, 0.3]
    key = "genetic_params" if mode == "genetic" else "optuna_params"
    params = {key: {**params[key], "n_trials": 10}}
    preview, batch = launch(db, make_manager(db, platform), twin_spec(strategy(db), mode, deltas, 1, **params))
    assert (preview["planned"], preview["trials_min"], preview["trials_max"]) == (10, 10, 10)
    assert (preview["new"], preview["duplicates"], preview["cached"], preview["invalid"]) == (5, 5, 0, 0)
    assert preview["exact"] is True
    assert platform.calls == batch["completed_count"] == 5 and batch["skipped_count"] == 5


@pytest.mark.parametrize("n_trials", [6, 7, 8])
def test_adaptive_preview_bounds_contain_the_launch(db, n_trials):
    platform = ParamPlatform()
    deltas = [0.1, 0.15, 0.2, 0.25, 0.3]
    spec = twin_spec(strategy(db), "genetic", deltas, 1,
                     genetic_params={"population_size": 3, "seed": 3, "n_trials": n_trials})
    preview, batch = launch(db, make_manager(db, platform), spec)
    # n_trials of 10 candidates in 5 twin pairs: at least ceil(n / 2) and at most 5 distinct identities.
    assert (preview["new_min"], preview["new_max"]) == (-(-n_trials // 2), 5)
    assert preview["new"] is None and preview["exact"] is False
    assert preview["new_min"] <= platform.calls <= preview["new_max"]
    assert platform.calls + batch["skipped_count"] == n_trials


def test_adaptive_preview_without_repeats_is_unchanged(db):
    platform = ParamPlatform()
    uuid = make_strategy(db)
    spec = SweepSpec(strategy_ids=[uuid], sweep_mode="genetic", objectives=MAX,
                     grid_params={"SHORT_PUT_DELTA": {"values": [0.1, 0.2, 0.3, 0.4]},
                                  "STOP_LOSS_PCT": {"values": [100, 200, 300]}},
                     genetic_params={"population_size": 3, "seed": 1, "n_trials": 7})
    preview, batch = launch(db, make_manager(db, platform), spec)
    assert (preview["new"], preview["duplicates"], preview["exact"]) == (7, 0, True)
    assert platform.calls == batch["completed_count"] == 7


# ---------------------------------------------------------------------------
# Concurrency is a sliding window, not lock-step chunks (GG-2)
# ---------------------------------------------------------------------------


class Window:
    """evaluate() double: the first candidate blocks until every other one has started.

    Lock-step chunks of ``concurrency`` never start candidate ``concurrency + 1``
    while the first is running, so they deadlock (time out); a sliding window
    keeps the other slots working through the queue.
    """

    def __init__(self, total):
        self.total = total
        self.started = []
        self.inflight = 0
        self.peak = 0
        self.all_started = asyncio.Event()

    async def __call__(self, params, meta):
        self.started.append(dict(params))
        self.inflight += 1
        self.peak = max(self.peak, self.inflight)
        try:
            if len(self.started) == self.total:
                self.all_started.set()
            if len(self.started) == 1:
                await self.all_started.wait()
            else:
                await asyncio.sleep(0)
        finally:
            self.inflight -= 1
        return [float(params["a"])]


@pytest.mark.asyncio
async def test_grid_keeps_every_slot_busy_while_one_backtest_is_slow():
    window = Window(16)
    rows = await asyncio.wait_for(
        GridSearchOptimizer().optimize(ParamSpace({"a": list(range(16))}), MAX, 16, window, concurrency=4), 5)
    assert window.peak == 4
    assert [r["params"]["a"] for r in rows] == list(range(16))        # recorded in candidate order
    assert [r["trial_number"] for r in rows] == list(range(1, 17))


@pytest.mark.asyncio
async def test_genetic_keeps_every_slot_busy_within_a_generation():
    window = Window(8)
    optimizer = GeneticOptimizer(population_size=8, generations=1, seed=4)
    rows = await asyncio.wait_for(optimizer.optimize(ParamSpace({"a": list(range(8))}), MAX, 8, window,
                                                     concurrency=4), 5)
    assert window.peak == 4 and len(rows) == 8
    assert sorted(r["params"]["a"] for r in rows) == list(range(8))
    assert [r["params"] for r in rows] == window.started                # recorded in evaluation order


@pytest.mark.asyncio
async def test_concurrent_grid_starts_nothing_after_cancel():
    cancel = asyncio.Event()
    started = []

    async def evaluate(params, meta):
        started.append(params["a"])
        if params["a"] == 3:
            cancel.set()
        await asyncio.sleep(0.01)
        return [1.0]

    rows = await GridSearchOptimizer().optimize(ParamSpace({"a": list(range(20))}), MAX, 20, evaluate,
                                                concurrency=2, cancel_event=cancel)
    assert max(started) <= 4                                           # only the other slot's candidate
    assert sorted(r["params"]["a"] for r in rows) == sorted(started)


@pytest.mark.asyncio
@pytest.mark.parametrize("concurrency", [1, 3])
async def test_grid_yields_between_candidates_that_never_await(concurrency):
    """Cache hits return without awaiting: the grid still yields, so the server
    stays responsive and a cancel from another task stops it."""
    cancel = asyncio.Event()
    calls = []

    async def evaluate(params, meta):
        calls.append(params["a"])
        return [1.0]

    async def cancel_soon():
        for _ in range(3):
            await asyncio.sleep(0)
        cancel.set()

    canceller = asyncio.create_task(cancel_soon())
    rows = await GridSearchOptimizer().optimize(ParamSpace({"a": list(range(200))}), MAX, 200, evaluate,
                                                concurrency=concurrency, cancel_event=cancel)
    await canceller
    assert 0 < len(calls) < 50
    assert sorted(r["params"]["a"] for r in rows) == sorted(calls)


# ---------------------------------------------------------------------------
# One generation with a population: the refusal names the lever (GG-5)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("genetic", [
    {"population_size": 4, "generations": 1},
    {"population_size": 2, "generations": 1, "n_trials": 600},
])
def test_one_generation_with_a_population_asks_for_more_generations(db, genetic):
    manager = make_manager(db, ParamPlatform())
    spec = SweepSpec(strategy_ids=[make_strategy(db)], sweep_mode="genetic", objectives=MAX,
                     grid_params={"SHORT_PUT_DELTA": {"min": 0.05, "max": 0.35, "increment": 0.01},
                                  "STOP_LOSS_PCT": {"min": 100, "max": 500, "increment": 20}},
                     genetic_params=genetic)
    with pytest.raises(SweepValidationError) as info:
        manager.plan_sweep(spec.resolved())
    message = str(info.value)
    assert "generations to at least 2" in message
    assert "Raise the budget or lower population_size" not in message
    # The lever named works: two generations are accepted.
    manager.plan_sweep(SweepSpec(**{**spec.to_json(), "genetic_params": {**genetic, "generations": 2}}).resolved())


def test_one_generation_short_of_budget_names_both_levers(db):
    manager = make_manager(db, ParamPlatform())
    spec = SweepSpec(strategy_ids=[make_strategy(db)], sweep_mode="genetic", objectives=MAX,
                     grid_params={"SHORT_PUT_DELTA": {"min": 0.05, "max": 0.35, "increment": 0.01}},
                     genetic_params={"population_size": 4, "generations": 1, "n_trials": 5})
    with pytest.raises(SweepValidationError) as info:
        manager.plan_sweep(spec.resolved())
    message = str(info.value)
    assert "generations to at least 2" in message and "raise the budget" in message
