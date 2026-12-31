"""Graduated profit / loss stops in the sweep paradigm.

The single-definition path already emitted schedule-shaped Starlark; the
gaps were in the sweep layers around it:

* the catalog offered no ``sweep_values`` and the frontend had no graduated
  sweep kind, so no row was ever rendered (and its comma split would have
  shredded a schedule into fragments);
* ``identity_params`` / ``ParamSpace`` did not canonicalise schedules, so
  the list and text spellings of one schedule got different run identities
  and were swept twice;
* ``prepare_values`` accepted wrong-sign schedules and ``plan_sweep``
  happily swept a schedule under an exit method that does not read it, so
  every value generated the same code -- the reported "no effect";
* the mock's synthetic edge was only source-hash pseudorandomness, with no
  directional response to a tighter / looser schedule.

These tests pin the fixes end to end: Starlark diffs, mock sensitivity,
space / identity dedup, plan validation and coupling, the four sweep modes
sampling a schedule space, and a resumable graduated grid.
"""

import asyncio
import json

import pytest

from backend.database import Database
from backend.optimizers.genetic_runner import GeneticOptimizer
from backend.optimizers.grid import GridSearchOptimizer, expand_range
from backend.optimizers.manager import OptimizerManager, SweepSpec, SweepValidationError, prepare_values
from backend.optimizers.optuna_runner import OptunaOptimizer
from backend.optimizers.params import identity_params, param_hash
from backend.optimizers.space import ParamSpace
from backend.param_catalog import ALL_PARAMS, expand_graduated_axis, validate_param_value
from backend.starlark_gen import generate_strategy_code
from packages.zerodtespx_api.dtespx_client.mock import (
    MockDteSpxClient,
    _graduated_edge_shift,
    _neutralise_graduated_constants,
)
from sweep_fakes import ParamPlatform, fake_generate, make_batch, make_strategy

MAX = [{"metric": "total_pnl", "direction": "maximize"}]
TWO = [{"metric": "total_pnl", "direction": "maximize"},
       {"metric": "max_drawdown_pct", "direction": "minimize"}]

GRADUATED_BASE = {
    "signal_type": "time",
    "STRUCTURE": "pcs",
    "SHORT_PUT_DELTA": 0.15,
    "LONG_PUT_METHOD": "WIDTH",
    "LONG_PUT_VALUE": 5,
    "ENTRY_TIME_START": "09:35",
    "ENTRY_TIME_END": "15:59",
    "EXIT_METHOD": "graduated_sl",
    "GRADUATED_SL": "(30,-200),(60,-100)",
    "PROFIT_TARGET_PCT": 50,
}


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "graduated.db")
    database.initialize()
    yield database
    database.close()


def make_manager(db, platform):
    manager = OptimizerManager(api_client_factory=lambda: platform, db=db)
    manager._generate_code = fake_generate
    return manager


def graduated_strategy(db, **overrides):
    params = {**GRADUATED_BASE, **overrides}
    params.pop("signal_type", None)
    return make_strategy(db, "graduated", params=params, signal_type="time")


# ---------------------------------------------------------------------------
# Catalog and Starlark
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["GRADUATED_TP", "GRADUATED_SL"])
def test_catalog_offers_sweep_values_that_validate(name):
    values = ALL_PARAMS[name].get("sweep_values") or []
    assert values, f"{name} has no sweep_values"
    for value in values:
        assert validate_param_value(name, value), (name, value)


def test_graduated_schedule_changes_the_generated_starlark():
    code_a = generate_strategy_code("t", GRADUATED_BASE)
    code_b = generate_strategy_code("t", {**GRADUATED_BASE, "GRADUATED_SL": "(30,-150),(60,-80)"})
    assert code_a != code_b
    diffs = [line for line, other in zip(code_a.splitlines(), code_b.splitlines()) if line != other]
    assert 'GRADUATED_SL = "(30,-200),(60,-100)"' in diffs
    assert '    for step in [[60.0, -1.0], [30.0, -2.0]]:' in diffs
    assert '    for step in [[60.0, -0.8], [30.0, -1.5]]:' in [line for line in code_b.splitlines()]


# ---------------------------------------------------------------------------
# Identity and dedup
# ---------------------------------------------------------------------------


def test_identity_params_folds_schedule_spellings():
    forms = ["[[60,-100],[30,-200]]", "(60,-100),(30,-200)", "(30,-200),(60,-100)"]
    assert {identity_params({"GRADUATED_SL": form})["GRADUATED_SL"] for form in forms} == {
        "(30,-200),(60,-100)"}
    hashes = {param_hash("t", "time", {"GRADUATED_SL": form}, "fp", "mock") for form in forms}
    assert len(hashes) == 1
    assert param_hash("t", "time", {"GRADUATED_SL": "(30,-200),(60,-100)"}, "fp", "mock") != param_hash(
        "t", "time", {"GRADUATED_SL": "(30,-150),(60,-80)"}, "fp", "mock")


def test_param_space_dedups_schedule_spellings():
    space = ParamSpace({"GRADUATED_SL": [
        "(30,-200),(60,-100)", "[[60,-100],[30,-200]]", "(60,-100),(30,-200)",
        "(30,-150),(60,-80)"]})
    assert space.values["GRADUATED_SL"] == ["(30,-200),(60,-100)", "(30,-150),(60,-80)"]
    assert space.size == 2
    assert space.indices_of({"GRADUATED_SL": "[[60,-100],[30,-200]]"}) == (0,)
    assert space.indices_of({"GRADUATED_SL": "(60,-100),(30,-200)"}) == (0,)


def test_prepare_values_rejects_wrong_sign_and_bad_minutes():
    accepted, rejected = prepare_values("GRADUATED_SL", [
        "(30,-200),(60,-100)", "(30,200)", "(0,-200)", "(30,-200),(30,-100)", "bad", ""])
    assert accepted == ["(30,-200),(60,-100)"]
    assert rejected == ["(30,200)", "(0,-200)", "(30,-200),(30,-100)", "bad", ""]
    assert prepare_values("GRADUATED_TP", ["(30,50),(60,25)", "(30,-50)"]) == (["(30,50),(60,25)"], ["(30,-50)"])
    assert prepare_values("GRADUATED_SL", ["(30,0)"])[1] == ["(30,0)"]


def test_expand_range_refuses_min_max_for_graduated():
    with pytest.raises(ValueError, match="values list"):
        expand_range("GRADUATED_SL", {"min": 30, "max": 60, "increment": 30})
    assert expand_range("GRADUATED_SL", {"values": ["(30,-200),(60,-100)"]}) == ["(30,-200),(60,-100)"]


# ---------------------------------------------------------------------------
# Axis sweep: step minutes and % cut-off axes
# ---------------------------------------------------------------------------


def test_catalog_offers_graduated_sweep_axes():
    for name, axes in (("GRADUATED_TP", ("minutes", "pct")), ("GRADUATED_SL", ("minutes", "pct"))):
        offered = ALL_PARAMS[name].get("sweep_axes") or []
        assert [a["axis"] for a in offered] == list(axes), name
        for axis in offered:
            assert axis["min"] <= axis["max"] and axis["step"] > 0
            assert ALL_PARAMS[name].get("sweep_axis_template"), name


def test_expand_graduated_axis_minutes_and_pct():
    assert expand_graduated_axis({"axis": "minutes", "min": 15, "max": 45, "increment": 15}, "GRADUATED_TP") == [
        "(15,50),(60,25)", "(30,50),(60,25)", "(45,50),(60,25)"]
    assert expand_graduated_axis({"axis": "pct", "min": 25, "max": 35, "increment": 5}, "GRADUATED_TP") == [
        "(30,25),(60,25)", "(30,30),(60,25)", "(30,35),(60,25)"]
    assert expand_graduated_axis({"axis": "pct", "min": -200, "max": -180, "increment": 10}, "GRADUATED_SL") == [
        "(30,-200),(60,-100)", "(30,-190),(60,-100)", "(30,-180),(60,-100)"]
    assert expand_graduated_axis({"axis": "pct", "values": [50, 25]}, "GRADUATED_TP") == [
        "(30,50),(60,25)", "(30,25),(60,25)"]
    with pytest.raises(ValueError, match="min and max"):
        expand_graduated_axis({"axis": "minutes", "min": 30}, "GRADUATED_TP")
    with pytest.raises(ValueError, match="greater than zero"):
        expand_graduated_axis({"axis": "pct", "min": 25, "max": 50, "increment": 0}, "GRADUATED_TP")


def test_expand_range_expands_graduated_axes_and_dedups():
    assert expand_range("GRADUATED_TP", {"axes": [
        {"axis": "minutes", "min": 15, "max": 30, "increment": 15},
        {"axis": "pct", "values": [50, 25]},
    ]}) == ["(15,50),(60,25)", "(30,50),(60,25)", "(30,25),(60,25)"]
    with pytest.raises(ValueError, match="graduated"):
        expand_range("SHORT_PUT_DELTA", {"axes": [{"axis": "minutes", "min": 15, "max": 30, "increment": 15}]})


def test_plan_expands_graduated_axes_into_the_space(db):
    manager = make_manager(db, ParamPlatform())
    uuid = graduated_strategy(db)
    spec = SweepSpec(strategy_ids=[uuid], sweep_mode="grid", objectives=MAX,
                     grid_params={"GRADUATED_SL": {"axes": [
                         {"axis": "minutes", "min": 15, "max": 30, "increment": 15},
                         {"axis": "pct", "min": -200, "max": -190, "increment": 10},
                     ]}})
    plan = manager.plan_sweep(spec.resolved())
    assert plan.strategies[0].space.values["GRADUATED_SL"] == [
        "(15,-200),(60,-100)", "(30,-200),(60,-100)", "(30,-190),(60,-100)"]
    assert plan.strategies[0].space.size == 3


def test_plan_refuses_wrong_sign_axis_values(db):
    manager = make_manager(db, ParamPlatform())
    uuid = graduated_strategy(db)
    spec = SweepSpec(strategy_ids=[uuid], sweep_mode="grid", objectives=MAX,
                     grid_params={"GRADUATED_SL": {"axes": [{"axis": "pct", "min": 100, "max": 200, "increment": 50}]}})
    with pytest.raises(SweepValidationError):
        manager.plan_sweep(spec.resolved())


def test_axis_expansion_validates_as_sweep_values():
    # The minutes axis stops at 45: at 60 the first step would land on the
    # template's second step's minute, a duplicate the schedule check refuses.
    for name, spec in (("GRADUATED_TP", {"axis": "minutes", "min": 15, "max": 45, "increment": 15}),
                       ("GRADUATED_TP", {"axis": "pct", "min": 25, "max": 50, "increment": 5}),
                       ("GRADUATED_SL", {"axis": "minutes", "min": 15, "max": 45, "increment": 15}),
                       ("GRADUATED_SL", {"axis": "pct", "min": -200, "max": -80, "increment": 10})):
        values, rejected = prepare_values(name, expand_graduated_axis(spec, name))
        assert rejected == [], (name, spec, rejected)
        assert values == expand_graduated_axis(spec, name)


# ---------------------------------------------------------------------------
# Plan: method coupling and fixed strategy overrides
# ---------------------------------------------------------------------------


def test_plan_refuses_a_schedule_under_the_wrong_method(db):
    manager = make_manager(db, ParamPlatform())
    uuid = graduated_strategy(db, EXIT_METHOD="standard")
    spec = SweepSpec(strategy_ids=[uuid], sweep_mode="grid", objectives=MAX,
                     grid_params={"GRADUATED_SL": {"values": ["(30,-200),(60,-100)", "(30,-150),(60,-80)"]}})
    with pytest.raises(SweepValidationError) as exc:
        manager.plan_sweep(spec.resolved())
    assert "does not read GRADUATED_SL" in str(exc.value)


def test_plan_allows_a_fixed_strategy_override_without_a_base_schedule(db):
    # A strategy whose base EXIT_METHOD is graduated_sl but which carries no
    # GRADUATED_SL is not a valid definition on its own; the sweep supplies
    # the schedule every candidate runs with, so the plan accepts it (the
    # candidates are validated one by one, with the swept value merged).
    manager = make_manager(db, ParamPlatform())
    params = {k: v for k, v in GRADUATED_BASE.items() if k not in ("signal_type", "GRADUATED_SL")}
    uuid = make_strategy(db, "graduated", params=params, signal_type="time")
    spec = SweepSpec(strategy_ids=[uuid], sweep_mode="grid", objectives=MAX,
                     grid_params={"GRADUATED_SL": {"values": ["(30,-200),(60,-100)", "(30,-150),(60,-80)"]}})
    plan = manager.plan_sweep(spec.resolved())
    assert plan.strategies[0].space.values["GRADUATED_SL"] == ["(30,-200),(60,-100)", "(30,-150),(60,-80)"]
    # The same holds when the method itself is a swept constant.
    spec2 = SweepSpec(strategy_ids=[uuid], sweep_mode="grid", objectives=MAX,
                      grid_params={"EXIT_METHOD": {"values": ["graduated_sl"]},
                                   "GRADUATED_SL": {"values": ["(30,-200),(60,-100)", "(30,-150),(60,-80)"]}})
    assert "GRADUATED_SL" in manager.plan_sweep(spec2.resolved()).strategies[0].space.values


def test_plan_allows_a_schedule_when_the_method_is_swept(db):
    manager = make_manager(db, ParamPlatform())
    uuid = graduated_strategy(db)
    spec = SweepSpec(strategy_ids=[uuid], sweep_mode="grid", objectives=MAX,
                     grid_params={
                         "EXIT_METHOD": {"values": ["graduated_sl", "standard"]},
                         "GRADUATED_SL": {"values": ["(30,-200),(60,-100)", "(30,-150),(60,-80)"]},
                     })
    plan = manager.plan_sweep(spec.resolved())
    assert plan.strategies[0].space.size == 4


# ---------------------------------------------------------------------------
# The four sweep modes see graduated values
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_grid_evaluates_every_graduated_schedule():
    space = ParamSpace({"GRADUATED_SL": ["(30,-200),(60,-100)", "(30,-150),(60,-80)", "(30,-150),(90,-80)"]})

    async def evaluate(params, meta):
        return [float(params["GRADUATED_SL"].count("-"))]

    rows = await GridSearchOptimizer(seed=1).optimize(space, MAX, 3, evaluate)
    assert [r["params"]["GRADUATED_SL"] for r in rows] == space.values["GRADUATED_SL"]


@pytest.mark.asyncio
async def test_optuna_and_nsga2_sample_graduated_as_categorical():
    space = ParamSpace({"GRADUATED_SL": ["(30,-200),(60,-100)", "(30,-150),(60,-80)", "(30,-150),(90,-80)"],
                        "GRADUATED_TP": ["(30,50),(60,25)", "(30,40),(90,20)"]})

    async def evaluate(params, meta):
        return [1.0]

    optimizer = OptunaOptimizer(seed=1)
    rows = await optimizer.optimize(space, MAX, 4, evaluate)
    assert {r["params"]["GRADUATED_SL"] for r in rows} <= set(space.values["GRADUATED_SL"])
    # Graduated schedules are categorical (index-based suggest), never ordered.
    assert "GRADUATED_SL__cat" in optimizer.study.trials[0].distributions
    assert "GRADUATED_SL__idx" not in optimizer.study.trials[0].distributions

    async def evaluate_two(params, meta):
        return [1.0, 2.0]

    nsga = OptunaOptimizer(seed=1, sampler="nsga2", population_size=2)
    rows = await nsga.optimize(space, TWO, 4, evaluate_two)
    assert len({(r["params"]["GRADUATED_SL"], r["params"]["GRADUATED_TP"]) for r in rows}) == len(rows)


@pytest.mark.asyncio
async def test_genetic_evolves_graduated_genes():
    space = ParamSpace({"GRADUATED_SL": ["(30,-200),(60,-100)", "(30,-150),(60,-80)", "(30,-150),(90,-80)"]})

    async def evaluate(params, meta):
        return [len(params["GRADUATED_SL"])]

    rows = await GeneticOptimizer(seed=1, population_size=2, generations=2).optimize(space, MAX, 4, evaluate)
    assert rows and {r["params"]["GRADUATED_SL"] for r in rows} <= set(space.values["GRADUATED_SL"])


def test_pareto_plan_runs_graduated_space(db):
    platform = ParamPlatform()
    manager = make_manager(db, platform)
    uuid = graduated_strategy(db)
    spec = SweepSpec(strategy_ids=[uuid], sweep_mode="pareto", objectives=TWO,
                     grid_params={"GRADUATED_SL": {"values": ["(30,-200),(60,-100)", "(30,-150),(60,-80)"]}},
                     optuna_params={"n_trials": 2, "population_size": 1, "seed": 1})
    plan = manager.plan_sweep(spec.resolved())
    assert plan.strategies[0].space.values["GRADUATED_SL"] == ["(30,-200),(60,-100)", "(30,-150),(60,-80)"]


# ---------------------------------------------------------------------------
# Mock sensitivity
# ---------------------------------------------------------------------------


def _mock_metrics(code):
    content = json.dumps({"source": code, "config": None}, sort_keys=True)
    return MockDteSpxClient.synthetic_snapshot(content, "h")["snapshot"]["results"]["metrics"]


def test_mock_shift_is_directional_and_sources_without_graduated_are_unchanged():
    code_a = generate_strategy_code("t", GRADUATED_BASE)
    code_b = generate_strategy_code("t", {**GRADUATED_BASE, "GRADUATED_SL": "(30,-150),(60,-80)"})
    assert _neutralise_graduated_constants(code_a) == _neutralise_graduated_constants(code_b)
    assert _graduated_edge_shift(code_a) > _graduated_edge_shift(code_b)
    metrics_a, metrics_b = _mock_metrics(code_a), _mock_metrics(code_b)
    assert metrics_a != metrics_b
    assert metrics_a["fees"] == metrics_b["fees"]  # same random path: same fill decisions

    code_tp = generate_strategy_code("t", {**GRADUATED_BASE, "EXIT_METHOD": "graduated_tp",
                                          "GRADUATED_TP": "(30,50),(60,25)"})
    code_tp_tight = generate_strategy_code("t", {**GRADUATED_BASE, "EXIT_METHOD": "graduated_tp",
                                                "GRADUATED_TP": "(30,40),(60,20)"})
    assert _graduated_edge_shift(code_tp_tight) > _graduated_edge_shift(code_tp)
    assert _mock_metrics(code_tp) != _mock_metrics(code_tp_tight)

    assert _graduated_edge_shift('EXIT_METHOD = "standard"\n') == 0.0
    plain = _mock_metrics('EXIT_METHOD = "standard"\nPROFIT_TARGET_PCT = 50\n')
    assert plain["n_trading_days"] == 60


# ---------------------------------------------------------------------------
# Resumable graduated grid (SQLite round-trip)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_resume_runs_the_remaining_graduated_candidates(db):
    uuid = graduated_strategy(db)
    platform = ParamPlatform()
    manager = make_manager(db, platform)
    schedules = ["(30,-200),(60,-100)", "(30,-150),(60,-100)", "(30,-150),(90,-80)"]
    batch = make_batch(db, [uuid], name="graduated", total=3)
    stored = SweepSpec(strategy_ids=[uuid], sweep_mode="grid", objectives=MAX,
                       grid_params={"GRADUATED_SL": {"values": schedules}})
    db.conn.execute("UPDATE sweep_batches SET request_json = ? WHERE id = ?",
                    (json.dumps(stored.resolved().to_json()), batch))
    db.conn.commit()
    db.update_sweep_batch_status(batch, "running")
    db.set_batch_progress(batch, total=3, completed=1)
    db.update_sweep_batch_status(batch, "cancelled")
    manager.mark_interrupted(batch, "orphan")

    assert await manager.control_sweep(batch, "restart") == "queued"
    await asyncio.wait_for(manager.active_sweeps[batch], 10)

    row = db.get_sweep_batch(batch)
    assert row["status"] == "completed"
    assert (row["completed_count"], row["skipped_count"], row["failed_count"]) == (3, 0, 0)
    assert platform.calls == 2  # one was already served; the resume billed only the rest
    sent = sorted(p["GRADUATED_SL"] for p in platform.submitted_params())
    assert sent == ["(30,-150),(60,-100)", "(30,-150),(90,-80)"]


def test_resume_round_trip_keeps_graduated_values(db):
    stored = SweepSpec(strategy_ids=["x"], sweep_mode="grid", objectives=MAX,
                       grid_params={"GRADUATED_SL": {"values": ["(30,-200),(60,-100)"]}})
    restored = SweepSpec.from_json(stored.resolved().to_json())
    assert restored.grid_params == {"GRADUATED_SL": {"values": ["(30,-200),(60,-100)"]}}
