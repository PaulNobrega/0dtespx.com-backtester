"""POST /api/sweeps/plan: the cache preview of a sweep, offline.

The preview takes the body of ``POST /api/sweeps``, validates it the same way
(identical 422 bodies) and reports, per strategy, the search space
(``combinations``), the trial budget (``planned``) and how many candidates the
sweep cache would serve (``cached``) versus backtest anew (``new``). It reuses
the run's own candidate identity, cache rule and candidate choice, so for a
grid the preview equals what the launch then does; for the adaptive modes it
reports guaranteed bounds and null where a count is not certain. It starts and
stores nothing.

The platform is :class:`sweep_fakes.ParamPlatform` and the generator
:func:`sweep_fakes.fake_generate`, as in ``test_sweep_api``.
"""

import asyncio
import time

import pytest

from backend import main
from backend.database import Database
from backend.metrics import METRICS_VERSION
from backend.optimizers import manager as manager_module
from backend.optimizers.grid import GridSearchOptimizer
from backend.optimizers.manager import OptimizerManager, SweepSpec, is_cache_hit
from backend.optimizers.space import ParamSpace
from packages.zerodtespx_api.dtespx_client.mock import MockDteSpxClient
from sweep_fakes import STRATEGY_PARAMS, ParamPlatform, fake_generate, make_strategy

TERMINAL = ("completed", "failed", "cancelled")
TWO = [{"metric": "total_pnl", "direction": "maximize"},
       {"metric": "max_drawdown_pct", "direction": "minimize"}]
DELTAS = [0.1, 0.2, 0.3, 0.4, 0.5]
STOPS = [100, 150, 200, 250]
#: 5 x 4 = 20 candidates.
SPACE = {"SHORT_PUT_DELTA": {"values": DELTAS}, "STOP_LOSS_PCT": {"values": STOPS}}
#: The first 3 deltas x all stops: 12 of SPACE's candidates.
PART = {"SHORT_PUT_DELTA": {"values": DELTAS[:3]}, "STOP_LOSS_PCT": {"values": STOPS}}


@pytest.fixture
def live(api, monkeypatch):
    platform = ParamPlatform()
    monkeypatch.setattr(main.app.state, "api_client", platform)
    monkeypatch.setattr(main.app.state, "logged_in", True)
    monkeypatch.setattr(main.optimizer_manager, "_generate_code", fake_generate)
    api.platform = platform
    api.strategy = make_strategy(api.db)
    return api


def body(uuids, **overrides):
    request = {
        "name": "t", "strategy_ids": list(uuids), "sweep_mode": "grid",
        "objective_metric": "total_pnl", "objective_direction": "maximize",
        "grid_params": {"SHORT_PUT_DELTA": {"values": [0.1, 0.2, 0.3]}},
        "concurrency": 1, "budget_pct": 100,
    }
    request.update(overrides)
    return {k: v for k, v in request.items() if v is not None}


def plan(api, request):
    response = api.post("/api/sweeps/plan", json=request)
    assert response.status_code == 200, response.text
    return response.json()


def start(api, request):
    response = api.post("/api/sweeps", json=request)
    assert response.status_code == 200, response.text
    return response.json()


def wait(api, batch_id, timeout=30.0):
    deadline = time.monotonic() + timeout
    while True:
        batch = api.get(f"/api/sweeps/{batch_id}").json()
        if batch["status"] in TERMINAL:
            return batch
        if time.monotonic() > deadline:
            raise AssertionError(f"sweep {batch_id} still {batch['status']}")
        time.sleep(0.02)


def run(api, request):
    started = start(api, request)
    return started, wait(api, started["batch_id"])


def only(preview):
    assert len(preview["strategies"]) == 1
    return preview["strategies"][0]


def table_counts(db):
    return {table: db.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("sweep_batches", "backtest_runs", "batch_runs", "strategies")}


def assert_exact_grid_row(row):
    assert row["exact"] is True
    assert row["cached"] + row["new"] + row["invalid"] + row["duplicates"] == row["planned"]
    assert (row["cached_min"], row["cached_max"]) == (row["cached"], row["cached"])
    assert (row["new_min"], row["new_max"]) == (row["new"], row["new"])
    assert row["trials_min"] == row["trials_max"] == row["planned"]


# ---------------------------------------------------------------------------
# Shape and grid == launch
# ---------------------------------------------------------------------------


def test_plan_of_a_full_grid_matches_its_launch(live):
    preview = plan(live, body([live.strategy]))
    row = only(preview)
    assert set(preview) >= {"total", "search_space", "strategies", "cached_total", "new_total", "warnings"}
    assert set(row) >= {"strategy_id", "name", "combinations", "planned", "cached", "new"}
    assert row["strategy_uuid"] == live.strategy and row["strategy_id"] == "sweep-orb"
    assert row["name"] == "sweep-orb" and row["params"] == ["SHORT_PUT_DELTA"]
    assert (row["combinations"], row["planned"], row["cached"], row["new"]) == (3, 3, 0, 3)
    assert (row["invalid"], row["duplicates"], row["cached_in_space"]) == (0, 0, 0)
    assert_exact_grid_row(row)
    assert (preview["total"], preview["search_space"]) == (3, 3)
    assert (preview["cached_total"], preview["new_total"], preview["exact"]) == (0, 3, True)
    assert preview["data_source"] == "live" and preview["sweep_mode"] == "grid"
    assert preview["warnings"] == []

    started, batch = run(live, body([live.strategy]))
    assert started["total"] == preview["total"] and started["search_space"] == preview["search_space"]
    assert started["strategies"][0]["budget"] == row["planned"]
    assert (started["cached_total"], started["new_total"]) == (0, 3)
    assert batch["status"] == "completed"
    assert (batch["completed_count"], batch["skipped_count"], batch["failed_count"]) == (3, 0, 0)
    assert live.platform.calls == row["new"]


def test_plan_of_a_budgeted_grid_picks_the_launch_candidates(live):
    request = body([live.strategy], grid_params=SPACE, budget_pct=35)
    before = only(plan(live, request))
    assert (before["combinations"], before["planned"], before["cached"], before["new"]) == (20, 7, 0, 7)
    assert before["cached_in_space"] is None  # a budgeted grid does not enumerate its space
    assert_exact_grid_row(before)

    started, batch = run(live, request)
    assert started["total"] == 7 and started["strategies"][0]["budget"] == 7
    assert (batch["completed_count"], batch["skipped_count"]) == (7, 0)

    # The same request again: exactly the launched candidates are cached.
    after = only(plan(live, request))
    assert (after["planned"], after["cached"], after["new"]) == (7, 7, 0)
    # And they are the grid's seeded sample (the optimizer's own choice).
    space = ParamSpace({"SHORT_PUT_DELTA": DELTAS, "STOP_LOSS_PCT": STOPS})
    chosen = list(GridSearchOptimizer().candidates(space, 7))
    submitted = [{k: p[k] for k in ("SHORT_PUT_DELTA", "STOP_LOSS_PCT")} for p in live.platform.submitted_params()]
    assert submitted == chosen

    # The whole grid now: 7 cached, 13 new, and the launch agrees.
    full = only(plan(live, body([live.strategy], grid_params=SPACE)))
    assert (full["planned"], full["cached"], full["new"], full["cached_in_space"]) == (20, 7, 13, 7)
    started, batch = run(live, body([live.strategy], grid_params=SPACE))
    assert (started["cached_total"], started["new_total"]) == (7, 13)
    assert (batch["completed_count"], batch["skipped_count"]) == (13, 7)
    assert live.platform.calls == 7 + 13


def test_budgeted_grid_without_budget_pct_runs_the_full_grid(live):
    request = body([live.strategy], grid_params=SPACE)
    request.pop("budget_pct")
    row = only(plan(live, request))
    assert (row["planned"], row["new"]) == (20, 20)
    assert start(live, request)["total"] == 20


# ---------------------------------------------------------------------------
# Cache counts follow the run's cache rule
# ---------------------------------------------------------------------------


def test_cached_counts_after_a_first_sweep(live):
    run(live, body([live.strategy]))  # 0.1, 0.2, 0.3 stored
    wider = body([live.strategy], grid_params={"SHORT_PUT_DELTA": {"values": DELTAS}})
    preview = plan(live, wider)
    row = only(preview)
    assert (row["planned"], row["cached"], row["new"], row["cached_in_space"]) == (5, 3, 2, 3)
    assert (preview["cached_total"], preview["new_total"]) == (3, 2)
    assert_exact_grid_row(row)

    started, batch = run(live, wider)
    assert (started["cached_total"], started["new_total"]) == (3, 2)
    assert (started["cached_min_total"], started["cached_max_total"]) == (3, 3)
    assert (started["new_min_total"], started["new_max_total"]) == (2, 2)
    assert (batch["completed_count"], batch["skipped_count"]) == (2, 3)
    assert live.platform.calls == 3 + 2


def test_overwrite_existing_makes_cached_zero(live):
    run(live, body([live.strategy]))
    preview = plan(live, body([live.strategy], overwrite_existing=True))
    row = only(preview)
    assert (row["cached"], row["new"], row["cached_in_space"]) == (0, 3, 0)
    assert preview["overwrite_existing"] is True
    assert any("overwrite_existing" in w for w in preview["warnings"])
    _, batch = run(live, body([live.strategy], overwrite_existing=True))
    assert (batch["completed_count"], batch["skipped_count"]) == (3, 0)
    assert live.platform.calls == 6


def test_a_generator_change_is_not_a_cache_hit(live, monkeypatch):
    run(live, body([live.strategy]))
    assert only(plan(live, body([live.strategy])))["cached"] == 3
    monkeypatch.setattr(main.optimizer_manager, "_generate_code",
                        lambda sid, sig, params: fake_generate(sid, sig, params, variant="v2"))
    row = only(plan(live, body([live.strategy])))
    assert (row["cached"], row["new"]) == (0, 3)


def test_stale_metrics_version_is_not_a_cache_hit(live):
    run(live, body([live.strategy]))
    live.db.conn.execute("UPDATE backtest_runs SET metrics_version = ?", (METRICS_VERSION - 1,))
    live.db.conn.commit()
    row = only(plan(live, body([live.strategy])))
    assert (row["cached"], row["new"]) == (0, 3)


def test_the_cache_is_checked_for_the_launch_data_source(live, monkeypatch):
    run(live, body([live.strategy]))  # ParamPlatform runs are "live"
    assert plan(live, body([live.strategy]))["data_source"] == "live"
    mock = MockDteSpxClient()
    monkeypatch.setattr(main, "_client_factory", lambda: mock)
    preview = plan(live, body([live.strategy]))
    assert preview["data_source"] == "mock"
    assert (only(preview)["cached"], only(preview)["new"]) == (0, 3)


def test_plan_and_sweep_share_one_cache_rule(live, monkeypatch):
    """The preview calls the manager's is_cache_hit, the same function the run uses."""
    run(live, body([live.strategy]))
    calls = []

    def refuse_everything(row, fingerprint, data_source, overwrite_existing=False):
        calls.append(row["param_hash"] if row else None)
        return False

    monkeypatch.setattr(manager_module, "is_cache_hit", refuse_everything)
    assert only(plan(live, body([live.strategy])))["cached"] == 0
    assert len(calls) == 3
    started, batch = run(live, body([live.strategy]))
    assert (started["cached_total"], started["new_total"]) == (0, 3)
    assert (batch["completed_count"], batch["skipped_count"]) == (3, 0)
    assert len(calls) == 3 + 3 + 3  # the plan, the launch's own preview, the run


def test_candidates_the_validator_refuses_are_counted_invalid(live):
    uuid = make_strategy(live.db, params={**STRATEGY_PARAMS, "SHORT_DELTA_STOP": 0.5})
    request = body([uuid], grid_params={"SHORT_DELTA_STOP": {"values": [0.05, 0.5, 0.6]}})
    preview = plan(live, request)
    row = only(preview)
    assert (row["planned"], row["cached"], row["new"], row["invalid"]) == (3, 0, 2, 1)
    assert_exact_grid_row(row)
    assert any("refused by the definition validator" in w for w in preview["warnings"])
    _, batch = run(live, request)
    assert (batch["completed_count"], batch["failed_count"]) == (2, 1)
    assert live.platform.calls == row["new"]
    # A failed (invalid) row is never a cache hit: a re-plan still counts it invalid.
    again = only(plan(live, request))
    assert (again["cached"], again["new"], again["invalid"]) == (2, 0, 1)


def _clone_strategy(db, uuid, new_uuid):
    """A second strategies row with the same strategy_id (legacy data can hold one)."""
    row = dict(db.conn.execute("SELECT * FROM strategies WHERE id = ?", (uuid,)).fetchone())
    row["id"] = new_uuid
    columns = ", ".join(row)
    db.conn.execute(f"INSERT INTO strategies ({columns}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
    db.conn.commit()
    return new_uuid


def test_a_candidate_repeated_by_a_later_strategy_is_a_duplicate(live):
    twin = _clone_strategy(live.db, live.strategy, "twin-uuid")
    request = body([live.strategy, twin])
    preview = plan(live, request)
    first, second = preview["strategies"]
    assert (first["new"], first["duplicates"]) == (3, 0)
    assert (second["new"], second["cached"], second["duplicates"]) == (0, 0, 3)
    assert_exact_grid_row(first) and assert_exact_grid_row(second)
    assert (preview["total"], preview["new_total"]) == (6, 3)
    _, batch = run(live, request)
    assert (batch["completed_count"], batch["skipped_count"]) == (3, 3)
    assert live.platform.calls == 3


def test_multi_strategy_plan_lists_every_strategy(live):
    other = make_strategy(live.db, strategy_id="sweep-two", name="Second")
    run(live, body([live.strategy]))
    preview = plan(live, body([live.strategy, other]))
    rows = {row["strategy_uuid"]: row for row in preview["strategies"]}
    assert rows[live.strategy]["cached"] == 3 and rows[other]["cached"] == 0
    assert rows[other]["name"] == "Second" and rows[other]["new"] == 3
    assert (preview["cached_total"], preview["new_total"], preview["total"]) == (3, 3, 6)


# ---------------------------------------------------------------------------
# Validation and side effects
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("overrides", [
    {"objective_metric": "pnl_dollars"},
    {"objective_direction": None},
    {"objective_direction": "up"},
    {"name": None},
    {"strategy_ids": ["no-such-strategy"]},
    {"strategy_ids": []},
    {"sweep_mode": "random"},
    {"grid_params": {"NOPE_PARAM": {"values": [1, 2]}}},
    {"grid_params": {"SHORT_PUT_DELTA": {"min": 0.4, "max": 0.1, "increment": 0.1}}},
    {"grid_params": {"SHORT_PUT_DELTA": {"values": []}}},
    {"grid_params": {}},
    {"grid_params": {"SHORT_PUT_DELTA": {"values": [1.5]}}},
    {"grid_params": {"PROFIT_TARGET_PCT": {"values": [25, 50]}}},
    {"sweep_mode": "pareto"},
    {"budget_pct": 0},
    {"concurrency": 0},
    {"sweep_mode": "optuna", "optuna_params": {"population_size": 10}},
    {"sweep_mode": "optuna", "optuna_params": {"n_trials": 0}},
    {"sweep_mode": "genetic", "genetic_params": {"elitism": 2}},
    {"sweep_mode": "pareto", "objectives": TWO, "grid_params": SPACE,
     "optuna_params": {"n_trials": 3, "population_size": 10}},
    {"sweep_mode": "genetic", "grid_params": SPACE, "genetic_params": {"n_trials": 5, "population_size": 4}},
    {"grid_params": {"SHORT_PUT_DELTA": {"min": 0.01, "max": 0.5, "increment": 0.01},
                     "STOP_LOSS_PCT": {"min": 100, "max": 300, "increment": 1}}},
])
def test_invalid_body_gets_the_same_422_as_the_launch(live, overrides):
    request = body([live.strategy], **overrides)
    launched = live.post("/api/sweeps", json=request)
    planned = live.post("/api/sweeps/plan", json=request)
    assert launched.status_code == 422, launched.text
    assert planned.status_code == 422, planned.text
    assert planned.json() == launched.json()
    assert live.get("/api/sweeps").json() == []
    assert live.platform.calls == 0


def test_plan_has_no_side_effects(live):
    run(live, body([live.strategy]))
    calls = live.platform.calls
    before = table_counts(live.db)
    events = []
    main.optimizer_manager.add_listener(events.append)
    try:
        for request in (
            body([live.strategy], grid_params={"SHORT_PUT_DELTA": {"values": DELTAS}}),
            body([live.strategy], grid_params=SPACE, budget_pct=50, overwrite_existing=True),
            body([live.strategy], grid_params=SPACE, sweep_mode="optuna", optuna_params={"n_trials": 5}),
            body([live.strategy], grid_params=SPACE, sweep_mode="genetic", genetic_params={"n_trials": 6}),
            body([live.strategy], grid_params=SPACE, sweep_mode="pareto", objectives=TWO,
                 optuna_params={"n_trials": 6}),
        ):
            plan(live, request)
    finally:
        main.optimizer_manager._listeners.remove(events.append)
    assert table_counts(live.db) == before
    assert live.platform.calls == calls
    assert events == []
    assert main.optimizer_manager.active_sweeps == {}


def test_plan_does_not_need_a_login_but_says_so(live, monkeypatch):
    monkeypatch.setattr(main, "_client_factory", lambda: None)
    preview = plan(live, body([live.strategy]))
    assert only(preview)["new"] == 3
    assert "Not logged in" in preview["warnings"][0]
    assert live.post("/api/sweeps", json=body([live.strategy])).status_code == 401


def test_plan_mentions_sweeps_that_may_fill_the_cache_first(live):
    gate = asyncio.Event()
    live.platform.gate = gate
    started = start(live, body([live.strategy]))
    try:
        preview = plan(live, body([live.strategy]))
        assert any("queued or running" in w for w in preview["warnings"])
    finally:
        live.post(f"/api/sweeps/{started['batch_id']}/control", json={"action": "cancel"})
        wait(live, started["batch_id"])


# ---------------------------------------------------------------------------
# Adaptive modes (optuna, genetic, pareto)
# ---------------------------------------------------------------------------


def test_adaptive_plan_with_an_empty_cache_is_exact(live):
    request = body([live.strategy], grid_params=SPACE, sweep_mode="optuna",
                   optuna_params={"n_trials": 6, "seed": 3})
    preview = plan(live, request)
    row = only(preview)
    assert (row["combinations"], row["planned"]) == (20, 6)
    assert (row["cached"], row["new"], row["invalid"], row["duplicates"]) == (0, 6, 0, 0)
    assert row["exact"] is True and row["cached_in_space"] == 0
    started, batch = run(live, request)
    assert started["total"] == 6 and (started["cached_total"], started["new_total"]) == (0, 6)
    assert (batch["completed_count"], batch["skipped_count"]) == (6, 0)


def test_adaptive_plan_with_a_partial_cache_reports_bounds_not_guesses(live):
    run(live, body([live.strategy], grid_params=PART))  # 12 of the 20 candidates stored
    request = body([live.strategy], grid_params=SPACE, sweep_mode="optuna",
                   optuna_params={"n_trials": 10, "seed": 7})
    preview = plan(live, request)
    row = only(preview)
    assert (row["planned"], row["cached_in_space"]) == (10, 12)
    # 10 distinct trials over 20 candidates, 12 cached: at least 2 and at most 10 hits.
    assert (row["cached"], row["new"], row["exact"]) == (None, None, False)
    assert (row["cached_min"], row["cached_max"], row["new_min"], row["new_max"]) == (2, 10, 0, 8)
    assert (preview["cached_total"], preview["new_total"]) == (None, None)
    assert (preview["cached_min_total"], preview["new_max_total"]) == (2, 8)
    assert "not known in advance" in preview["warnings"][0]

    started, batch = run(live, request)
    assert (started["cached_total"], started["new_total"]) == (None, None)
    assert (started["cached_min_total"], started["cached_max_total"]) == (2, 10)
    assert batch["completed_count"] + batch["skipped_count"] == 10
    assert 2 <= batch["skipped_count"] <= 10 and 0 <= batch["completed_count"] <= 8


def test_adaptive_plan_covering_the_whole_space_is_exact(live):
    run(live, body([live.strategy], grid_params=PART))
    for mode, extra in (("optuna", {"optuna_params": {"n_trials": 20, "seed": 1}}),
                        ("genetic", {"genetic_params": {"n_trials": 20, "seed": 1}})):
        request = body([live.strategy], grid_params=SPACE, sweep_mode=mode, **extra)
        row = only(plan(live, request))
        assert (row["planned"], row["cached"], row["new"], row["exact"]) == (20, 12, 8, True), mode
    _, batch = run(live, body([live.strategy], grid_params=SPACE, sweep_mode="optuna",
                              optuna_params={"n_trials": 20, "seed": 1}))
    assert (batch["completed_count"], batch["skipped_count"]) == (8, 12)


def test_adaptive_plan_over_a_fully_cached_space_runs_nothing_new(live):
    run(live, body([live.strategy], grid_params=SPACE))
    calls = live.platform.calls
    request = body([live.strategy], grid_params=SPACE, sweep_mode="pareto", objectives=TWO,
                   optuna_params={"n_trials": 8, "seed": 5})
    row = only(plan(live, request))
    assert (row["cached"], row["new"], row["exact"]) == (8, 0, True)
    _, batch = run(live, request)
    assert (batch["completed_count"], batch["skipped_count"]) == (0, 8)
    assert live.platform.calls == calls


def test_optuna_timeout_drops_the_guaranteed_minimums(live):
    run(live, body([live.strategy], grid_params=PART))
    request = body([live.strategy], grid_params=SPACE, sweep_mode="optuna",
                   optuna_params={"n_trials": 20, "seed": 1, "timeout_s": 600})
    preview = plan(live, request)
    row = only(preview)
    assert (row["trials_min"], row["trials_max"]) == (0, 20)
    assert (row["cached"], row["cached_min"], row["cached_max"]) == (None, 0, 12)
    assert (row["new"], row["new_min"], row["new_max"]) == (None, 0, 8)
    assert any("timeout_s" in w for w in preview["warnings"])


def test_genetic_generations_cap_is_reported(live):
    request = body([live.strategy], grid_params=SPACE, sweep_mode="genetic",
                   genetic_params={"generations": 1, "seed": 2})
    preview = plan(live, request)
    row = only(preview)
    # budget 100 % of 20; default population 20 // 4 = 5; one generation = 5 trials,
    # which is what the plan (and the launch total) count (SWP-4).
    assert (row["planned"], row["trials_min"], row["trials_max"]) == (5, 5, 5)
    assert (row["cached"], row["new"], row["exact"]) == (0, 5, True)
    assert any("stops after 1 generation(s) of 5" in w and "runs 5 of the 20 trials" in w
               for w in preview["warnings"])
    started, batch = run(live, request)
    assert started["total"] == 5
    assert (batch["status"], batch["completed_count"]) == ("completed", 5)
    assert live.platform.calls == 5


def test_adaptive_space_above_the_preview_limit_uses_stored_runs(live, monkeypatch):
    monkeypatch.setattr(main.optimizer_manager, "PREVIEW_ENUMERATION_LIMIT", 10)
    request = body([live.strategy], grid_params=SPACE, sweep_mode="optuna", optuna_params={"n_trials": 6})
    preview = plan(live, request)
    row = only(preview)
    assert row["cached_in_space"] is None and row["invalid"] is None
    assert (row["cached"], row["cached_max"]) == (0, 0)  # nothing stored for this strategy
    assert (row["new"], row["new_min"], row["new_max"]) == (None, 0, 6)
    assert any("too large to check" in w for w in preview["warnings"])

    run(live, body([live.strategy]))  # 3 completed runs of this strategy
    row = only(plan(live, request))
    assert (row["cached"], row["cached_min"], row["cached_max"]) == (None, 0, 3)


def test_grid_previews_are_never_cut_by_the_preview_limit(live, monkeypatch):
    monkeypatch.setattr(main.optimizer_manager, "PREVIEW_ENUMERATION_LIMIT", 1)
    row = only(plan(live, body([live.strategy], grid_params=SPACE)))
    assert (row["planned"], row["new"], row["cached_in_space"]) == (20, 20, 0)


# ---------------------------------------------------------------------------
# Manager level
# ---------------------------------------------------------------------------


def test_is_cache_hit_rule():
    from backend.optimizers.params import code_fingerprint

    code = fake_generate("s", "orb", {"A": 1})
    fp = code_fingerprint(code)
    row = {"status": "completed", "data_source": "live", "code_fingerprint": fp, "metrics_version": METRICS_VERSION}
    assert is_cache_hit(row, fp, "live")
    assert not is_cache_hit(row, fp, "live", overwrite_existing=True)
    assert not is_cache_hit(row, fp, "mock")
    assert not is_cache_hit(None, fp, "live")
    assert not is_cache_hit({**row, "status": "failed"}, fp, "live")
    assert not is_cache_hit({**row, "metrics_version": METRICS_VERSION - 1}, fp, "live")
    assert not is_cache_hit(row, None, "live")
    assert not is_cache_hit(row, "other", "live")
    legacy = {**row, "code_fingerprint": None, "starlark_code": code}
    assert is_cache_hit(legacy, fp, "live")


def test_preview_sweep_matches_execute_at_manager_level(tmp_path):
    db = Database(tmp_path / "plan.db")
    db.initialize()
    try:
        platform = ParamPlatform()
        manager = OptimizerManager(api_client_factory=lambda: platform, db=db)
        manager._generate_code = fake_generate
        uuid = make_strategy(db)
        spec = SweepSpec(strategy_ids=[uuid], sweep_mode="grid",
                         objectives=[{"metric": "total_pnl", "direction": "maximize"}],
                         grid_params=SPACE, budget_pct=40).resolved()
        sweep_plan = manager.plan_sweep(spec)
        preview = asyncio.run(manager.preview_sweep(sweep_plan, "live"))
        assert (preview["total"], preview["new_total"], preview["cached_total"]) == (8, 8, 0)
        assert db.count_backtest_runs() == 0 and db.list_sweep_batches() == []

        batch = db.create_sweep_batch(
            name="t", strategy_ids=[uuid], sweep_mode="grid", objective_metric="total_pnl",
            objective_direction="maximize", budget_pct=40, overwrite_existing=False, concurrency=1,
            total_combinations=sweep_plan.total_budget, objectives=sweep_plan.spec.objectives, data_source="live",
        )
        asyncio.run(asyncio.wait_for(manager.execute(batch, spec), 20))
        row = db.get_sweep_batch(batch)
        assert (row["completed_count"], row["skipped_count"]) == (8, 0)
        again = asyncio.run(manager.preview_sweep(manager.plan_sweep(spec), "live"))
        assert (again["cached_total"], again["new_total"]) == (8, 0)
        # The mock backend never reuses live results.
        mock = asyncio.run(manager.preview_sweep(manager.plan_sweep(spec), "mock"))
        assert (mock["cached_total"], mock["new_total"]) == (0, 8)
    finally:
        db.close()
