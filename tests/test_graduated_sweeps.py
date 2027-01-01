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
from backend.param_catalog import ALL_PARAMS, expand_graduated_step_ranges, validate_param_value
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
# Per-step sweep: a range for each step's minutes and %
# ---------------------------------------------------------------------------


def test_catalog_says_graduated_steps_are_swept_individually():
    for name in ("GRADUATED_TP", "GRADUATED_SL"):
        assert ALL_PARAMS[name].get("param_type") == "graduated", name
        assert not ALL_PARAMS[name].get("sweep_axes"), name


def test_expand_step_ranges_text_and_list():
    assert expand_graduated_step_ranges("([15,45,5],[-200,-150,10])", "GRADUATED_SL", "(30,-200),(60,-100)") == (
        ["(15,-200),(60,-100)", "(15,-190),(60,-100)", "(15,-180),(60,-100)", "(15,-170),(60,-100)",
         "(15,-160),(60,-100)", "(15,-150),(60,-100)", "(20,-200),(60,-100)", "(20,-190),(60,-100)",
         "(20,-180),(60,-100)", "(20,-170),(60,-100)", "(20,-160),(60,-100)", "(20,-150),(60,-100)",
         "(25,-200),(60,-100)", "(25,-190),(60,-100)", "(25,-180),(60,-100)", "(25,-170),(60,-100)",
         "(25,-160),(60,-100)", "(25,-150),(60,-100)", "(30,-200),(60,-100)", "(30,-190),(60,-100)",
         "(30,-180),(60,-100)", "(30,-170),(60,-100)", "(30,-160),(60,-100)", "(30,-150),(60,-100)",
         "(35,-200),(60,-100)", "(35,-190),(60,-100)", "(35,-180),(60,-100)", "(35,-170),(60,-100)",
         "(35,-160),(60,-100)", "(35,-150),(60,-100)", "(40,-200),(60,-100)", "(40,-190),(60,-100)",
         "(40,-180),(60,-100)", "(40,-170),(60,-100)", "(40,-160),(60,-100)", "(40,-150),(60,-100)",
         "(45,-200),(60,-100)", "(45,-190),(60,-100)", "(45,-180),(60,-100)", "(45,-170),(60,-100)",
         "(45,-160),(60,-100)", "(45,-150),(60,-100)"], "(30,-200),(60,-100)")
    # the list form is one [minutes], [pct] pair per step
    assert expand_graduated_step_ranges([[[20, 45, 5], [-150, -100, 10]]], "GRADUATED_SL",
                                        "(30,-200),(60,-100)", swept=[0])[0][0] == "(20,-150),(60,-100)"
    # two steps swept: the product of both ranges
    values, base = expand_graduated_step_ranges(
        "([20,30,5],[-150,-100,10]),([40,50,5],[-90,-60,5])", "GRADUATED_SL", "(30,-200),(60,-100)")
    assert base == "(30,-200),(60,-100)" and len(values) == 3 * 6 * 3 * 7
    assert values[0] == "(20,-150),(40,-90)" and values[-1] == "(30,-100),(50,-60)"


def test_expand_step_ranges_refuses_bad_ranges():
    with pytest.raises(ValueError, match=r"minutesMin,minutesMax,increment"):
        expand_graduated_step_ranges("([15,60],[30,50,5])", "GRADUATED_SL", "(30,-200),(60,-100)")
    with pytest.raises(ValueError, match="increment above zero"):
        expand_graduated_step_ranges("([15,60,0],[-200,-150,10])", "GRADUATED_SL", "(30,-200),(60,-100)")
    with pytest.raises(ValueError, match="minimum 60.0 above its maximum 15.0"):
        expand_graduated_step_ranges("([60,15,5],[-200,-150,10])", "GRADUATED_SL", "(30,-200),(60,-100)")
    with pytest.raises(ValueError, match="one minute"):
        expand_graduated_step_ranges("([15,60,5],[-200,-150,10])", "GRADUATED_SL", "(30,-200),(60,-100)",
                                     swept=[1])
    with pytest.raises(ValueError, match="base schedule"):
        expand_graduated_step_ranges("([15,60,5],[-200,-150,10])", "GRADUATED_SL", "")


def test_expand_range_accepts_step_ranges_with_a_base():
    assert expand_range("GRADUATED_TP", {
        "ranges": "([30,50,5],[40,60,5])", "base": "(30,50)"}) == [
        "(30,40)", "(30,45)", "(30,50)", "(30,55)", "(30,60)",
        "(35,40)", "(35,45)", "(35,50)", "(35,55)", "(35,60)",
        "(40,40)", "(40,45)", "(40,50)", "(40,55)", "(40,60)",
        "(45,40)", "(45,45)", "(45,50)", "(45,55)", "(45,60)",
        "(50,40)", "(50,45)", "(50,50)", "(50,55)", "(50,60)"]
    with pytest.raises(ValueError, match="graduated schedules only"):
        expand_range("SHORT_PUT_DELTA", {"ranges": "([30,50,5],[40,60,5])", "base": "(30,50)"})
    with pytest.raises(ValueError, match="base schedule"):
        expand_range("GRADUATED_TP", {"ranges": "([30,50,5],[40,60,5])"})


def test_plan_expands_step_ranges_into_the_space(db):
    manager = make_manager(db, ParamPlatform())
    uuid = graduated_strategy(db)
    spec = SweepSpec(strategy_ids=[uuid], sweep_mode="grid", objectives=MAX,
                     grid_params={"GRADUATED_SL": {"ranges": "([15,45,5],[-200,-150,10])",
                                                   "base": "(30,-200),(60,-100)", "swept": [0]}})
    plan = manager.plan_sweep(spec.resolved())
    values = plan.strategies[0].space.values["GRADUATED_SL"]
    assert len(values) == 42 and values[0] == "(15,-200),(60,-100)" and values[-1] == "(45,-150),(60,-100)"
    assert all(v.endswith(",(60,-100)") for v in values)  # the unswept step is held
    assert plan.strategies[0].space.size == 42


def test_plan_refuses_a_wrong_sign_step_range(db):
    manager = make_manager(db, ParamPlatform())
    uuid = graduated_strategy(db)
    spec = SweepSpec(strategy_ids=[uuid], sweep_mode="grid", objectives=MAX,
                     grid_params={"GRADUATED_SL": {"ranges": "([15,45,5],[200,250,10])",
                                                   "base": "(30,-200),(60,-100)", "swept": [0]}})
    with pytest.raises(SweepValidationError, match="invalid sweep value"):
        manager.plan_sweep(spec.resolved())


def test_step_expansion_validates_as_sweep_values():
    for name, base, ranges in (
            ("GRADUATED_TP", "(30,50)", "([15,45,5],[25,50,5])"),
            ("GRADUATED_SL", "(30,-200),(60,-100)", "([15,45,5],[-200,-150,10])"),
            ("GRADUATED_SL", "(30,-200),(60,-100)",
             "([20,30,5],[-150,-100,10]),([40,50,5],[-90,-60,5])")):
        values, _base = expand_graduated_step_ranges(ranges, name, base)
        accepted, rejected = prepare_values(name, values)
        assert rejected == [], (name, ranges, rejected)
        assert accepted == values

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
