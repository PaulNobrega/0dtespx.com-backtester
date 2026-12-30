"""POST /api/sweeps end to end, offline.

The app's API client is replaced by :class:`sweep_fakes.ParamPlatform`
(deterministic, parameter-dependent metrics) and the Starlark generator by
:func:`sweep_fakes.fake_generate`, so every mode runs a real sweep through
planning, the optimizer, persistence, batch membership and the summary.
"""

import itertools
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from backend import main
from backend.param_catalog import ALL_PARAMS
from backend.optimizers import pareto
from sweep_fakes import STRATEGY_PARAMS, ParamPlatform, drawdown_pct_of, fake_generate, make_strategy, pnl_of

TERMINAL = ("completed", "failed", "cancelled")
TWO = [{"metric": "total_pnl", "direction": "maximize"},
       {"metric": "max_drawdown_pct", "direction": "minimize"}]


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


def start(api, request):
    response = api.post("/api/sweeps", json=request)
    assert response.status_code == 200, response.text
    return response.json()


def wait(api, batch_id, timeout=20.0):
    deadline = time.monotonic() + timeout
    while True:
        batch = api.get(f"/api/sweeps/{batch_id}").json()
        if batch["status"] in TERMINAL:
            return batch
        if time.monotonic() > deadline:
            raise AssertionError(f"sweep {batch_id} still {batch['status']}")
        time.sleep(0.02)


def runs_of(api, batch_id, **query):
    params = "&".join(f"{k}={v}" for k, v in {"batch_id": batch_id, "limit": 1000, **query}.items())
    return api.get(f"/api/runs?{params}").json()["runs"]


def detail_text(response):
    detail = response.json()["detail"]
    if isinstance(detail, str):
        return detail
    assert all(isinstance(item.get("msg"), str) and item.get("loc") for item in detail)
    return " | ".join(".".join(str(part) for part in item["loc"][1:]) + ": " + item["msg"] for item in detail)


def full(params):
    return {**STRATEGY_PARAMS, **params}


# Out-of-range stop values derived from the catalog, so the test follows the
# catalog's declared bounds instead of hard-coding one version of them.
_STOP = ALL_PARAMS["STOP_LOSS_PCT"]
_BELOW_STOP_MIN = _STOP["min_value"] - 5
_ABOVE_STOP_MAX = _STOP["max_value"] * 10


# ---------------------------------------------------------------------------
# Validation (OPT-13, EXIT-V2, OPT-6)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("overrides, message", [
    ({"objective_metric": "pnl_dollars"}, "objective"),
    ({"objective_direction": None}, "direction"),
    ({"objective_direction": "up"}, "objective_direction"),
    ({"strategy_ids": ["no-such-strategy"]}, "does not exist"),
    ({"strategy_ids": []}, "strategy_ids"),
    ({"sweep_mode": "random"}, "sweep_mode"),
    ({"grid_params": {"NOPE_PARAM": {"values": [1, 2]}}}, "Unknown parameter"),
    ({"grid_params": {"SHORT_PUT_DELTA": {"min": 0.4, "max": 0.1, "increment": 0.1}}}, "greater than max"),
    ({"grid_params": {"SHORT_PUT_DELTA": {"min": 0.1}}}, "needs both min and max"),
    ({"grid_params": {"SHORT_PUT_DELTA": {"values": []}}}, "empty"),
    ({"grid_params": {}}, "at least one sweep parameter"),
    ({"grid_params": {"STOP_LOSS_PCT": {"values": [_BELOW_STOP_MIN, 100]}}}, "invalid sweep value"),
    ({"grid_params": {"STOP_LOSS_PCT": {"values": [100, _ABOVE_STOP_MAX]}}}, "invalid sweep value"),
    ({"grid_params": {"SHORT_PUT_DELTA": {"values": [1.5]}}}, "invalid sweep value"),
    ({"grid_params": {"SHORT_PUT_DELTA": {"values": [True]}}}, "invalid sweep value"),
    ({"grid_params": {"PROFIT_TARGET_PCT": {"values": [25, 50]}}}, "not defined by any selected strategy"),
    ({"sweep_mode": "pareto"}, "at least two objectives"),
    ({"objectives": [{"metric": "total_pnl", "direction": "maximize"}] * 2}, "once"),
    ({"objectives": [{"metric": "total_pnl"}]}, "direction"),
    ({"sweep_mode": "optuna", "optuna_params": {"population_size": 10}}, "pareto"),
    ({"sweep_mode": "optuna", "optuna_params": {"n_trials": 5, "sampler": "cmaes"}}, "sampler"),
    ({"sweep_mode": "optuna", "optuna_params": {"n_trials": 0}}, "n_trials"),
    ({"sweep_mode": "genetic", "genetic_params": {"elitism": 2}}, "elitism"),
    ({"grid_params": {"SHORT_PUT_DELTA": {"min": 0.01, "max": 0.5, "increment": 0.01},
                      "STOP_LOSS_PCT": {"min": 100, "max": 300, "increment": 1}}}, "capped at 5000"),
])
def test_invalid_requests_get_a_readable_422(live, overrides, message):
    before = len(live.get("/api/sweeps").json())
    response = live.post("/api/sweeps", json=body([live.strategy], **overrides))
    assert response.status_code == 422, response.text
    assert message.lower() in detail_text(response).lower()
    assert len(live.get("/api/sweeps").json()) == before  # nothing queued
    assert live.platform.calls == 0


def test_large_spaces_are_fine_for_optuna_and_genetic(live):
    """OPT-6: the 5000 cap bounds the trial budget, not the search space."""
    grid = {"SHORT_PUT_DELTA": {"min": 0.01, "max": 0.5, "increment": 0.01},
            "STOP_LOSS_PCT": {"min": 100, "max": 300, "increment": 1}}
    for mode, extra in (("optuna", {"optuna_params": {"n_trials": 12, "seed": 1}}),
                        ("genetic", {"genetic_params": {"population_size": 4, "generations": 3, "seed": 1}})):
        started = start(live, body([live.strategy], sweep_mode=mode, grid_params=grid, **extra))
        assert started["search_space"] == 50 * 201 and started["total"] == 12
        batch = wait(live, started["batch_id"])
        assert batch["status"] == "completed" and batch["total_combinations"] == 12


def test_swept_values_are_validated_raw_and_never_rescaled(live):
    """EXIT-V2: STOP_LOSS_PCT 150 means 150 %; values are not re-interpreted."""
    started = start(live, body([live.strategy], grid_params={
        "STOP_LOSS_PCT": {"values": [150, 400]}, "SHORT_PUT_DELTA": {"values": [0.5]}}))
    assert wait(live, started["batch_id"])["status"] == "completed"
    sent = sorted((p["STOP_LOSS_PCT"], p["SHORT_PUT_DELTA"]) for p in live.platform.submitted_params())
    assert sent == [(150, 0.5), (400, 0.5)]


def test_not_logged_in_is_401_and_queues_nothing(live):
    # Plain assignment: the fixture's monkeypatch already restores this key.
    main.app.state.logged_in = False
    response = live.post("/api/sweeps", json=body([live.strategy]))
    assert response.status_code == 401 and "Log in" in response.json()["detail"]
    assert live.get("/api/sweeps").json() == []
    assert live.db.conn.execute("SELECT COUNT(*) FROM backtest_runs").fetchone()[0] == 0


# ---------------------------------------------------------------------------
# Multi-strategy (OPT-5, UI-2)
# ---------------------------------------------------------------------------


def test_every_selected_strategy_is_swept(live):
    other = make_strategy(live.db, strategy_id="second-orb", params={**STRATEGY_PARAMS, "SHORT_PUT_DELTA": 0.2})
    started = start(live, body([live.strategy, other]))
    assert [s["budget"] for s in started["strategies"]] == [3, 3] and started["total"] == 6
    batch = wait(live, started["batch_id"])
    assert (batch["status"], batch["completed_count"]) == ("completed", 6)
    runs = runs_of(live, batch["id"])
    assert sorted(r["strategy_id"] for r in runs) == ["second-orb"] * 3 + ["sweep-orb"] * 3


def test_strategy_without_the_swept_parameter_is_rejected(live):
    bare = make_strategy(live.db, strategy_id="bare", params={"STOP_LOSS_PCT": 200, "STRUCTURE": "pcs"})
    response = live.post("/api/sweeps", json=body([live.strategy, bare]))
    assert response.status_code == 422
    assert "defines none of the swept parameters" in detail_text(response)


def test_each_strategy_sweeps_the_parameters_it_defines(live):
    vix_only = make_strategy(live.db, strategy_id="vix-only", params={"VIX_MIN": 12, "STRUCTURE": "pcs"})
    started = start(live, body([live.strategy, vix_only], grid_params={
        "SHORT_PUT_DELTA": {"values": [0.1, 0.2]}, "VIX_MIN": {"values": [12, 14]}}))
    assert [s["budget"] for s in started["strategies"]] == [4, 2]
    assert wait(live, started["batch_id"])["completed_count"] == 6


# ---------------------------------------------------------------------------
# Modes end to end
# ---------------------------------------------------------------------------

GRID = {"SHORT_PUT_DELTA": {"values": [0.1, 0.2, 0.3]}, "STOP_LOSS_PCT": {"values": [100, 200]}}


@pytest.mark.parametrize("metric, direction, expected", [
    ("total_pnl", "maximize", (0.3, 200)),
    ("max_drawdown_pct", "minimize", (0.1, 100)),
    ("max_drawdown", "minimize", (0.1, 100)),   # stored as a positive magnitude (OPT-DESIGN-1)
])
def test_grid_sweep_persists_and_finds_the_best_run(live, metric, direction, expected):
    started = start(live, body([live.strategy], grid_params=GRID,
                               objective_metric=metric, objective_direction=direction))
    batch = wait(live, started["batch_id"])
    assert (batch["status"], batch["completed_count"], batch["total_combinations"]) == ("completed", 6, 6)
    assert batch["objectives"] == [{"metric": metric, "direction": direction}]
    runs = runs_of(live, batch["id"])
    assert len(runs) == 6 and all(r["data_source"] == "live" for r in runs)
    for run in runs:
        assert run["total_pnl"] == pytest.approx(pnl_of(full(run["params"])))
        assert run["max_drawdown_pct"] == pytest.approx(drawdown_pct_of(full(run["params"])))
        assert run["max_drawdown"] >= 0
    best = live.get(f"/api/runs/{batch['best_run_id']}").json()
    assert (best["params"]["SHORT_PUT_DELTA"], best["params"]["STOP_LOSS_PCT"]) == expected
    assert batch["best_score"] == pytest.approx(best[metric])
    assert live.get(f"/api/runs?batch_id={batch['id']}&pareto_only=1").json()["runs"][0]["id"] == best["id"]

    progress = live.get(f"/api/sweeps/{batch['id']}/progress").json()
    assert progress["eta_seconds"] is None and progress["completed"] == 6

    # Re-run: everything is served from cache and still belongs to the new batch.
    again = wait(live, start(live, body([live.strategy], grid_params=GRID, objective_metric=metric,
                                        objective_direction=direction))["batch_id"])
    assert (again["completed_count"], again["skipped_count"]) == (0, 6)
    assert live.platform.calls == 6
    assert again["best_run_id"] == batch["best_run_id"]
    assert len(runs_of(live, again["id"])) == 6


def test_optuna_sweep(live):
    grid = {"SHORT_PUT_DELTA": {"min": 0.05, "max": 0.5, "increment": 0.05},
            "STOP_LOSS_PCT": {"min": 100, "max": 300, "increment": 50}}
    started = start(live, body([live.strategy], sweep_mode="optuna", grid_params=grid,
                               optuna_params={"n_trials": 15, "seed": 4}))
    assert (started["search_space"], started["total"]) == (50, 15)
    batch = wait(live, started["batch_id"])
    assert (batch["status"], batch["completed_count"]) == ("completed", 15)
    assert batch["optimizer_params"]["optuna_params"]["seed"] == 4
    runs = runs_of(live, batch["id"])
    assert len({(r["params"]["SHORT_PUT_DELTA"], r["params"]["STOP_LOSS_PCT"]) for r in runs}) == 15
    assert batch["best_run_id"] == max(runs, key=lambda r: (r["total_pnl"], -r["id"]))["id"]
    trials = sorted(m["trial_number"] for m in live.db.get_batch_runs(batch["id"]))
    assert trials == list(range(1, 16))


def test_optuna_seed_is_generated_and_recorded_when_omitted(live):
    started = start(live, body([live.strategy], sweep_mode="optuna", optuna_params={"n_trials": 2}))
    batch = wait(live, started["batch_id"])
    assert isinstance(batch["optimizer_params"]["optuna_params"]["seed"], int)


def test_genetic_sweep(live):
    grid = {"SHORT_PUT_DELTA": {"min": 0.05, "max": 0.5, "increment": 0.05},
            "STOP_LOSS_PCT": {"min": 100, "max": 300, "increment": 50}}
    started = start(live, body([live.strategy], sweep_mode="genetic", grid_params=grid,
                               objective_metric="max_drawdown_pct", objective_direction="minimize",
                               genetic_params={"population_size": 4, "generations": 4, "seed": 2,
                                               "elitism_size": 5}))
    assert started["total"] == 16
    batch = wait(live, started["batch_id"])
    assert (batch["status"], batch["completed_count"]) == ("completed", 16)
    links = live.db.get_batch_runs(batch["id"])
    assert sorted({m["generation"] for m in links}) == [1, 2, 3, 4]  # no early stop (OPT-11)
    runs = runs_of(live, batch["id"])
    assert batch["best_run_id"] == min(runs, key=lambda r: (r["max_drawdown_pct"], r["id"]))["id"]


def test_pareto_sweep_front_matches_brute_force(live):
    grid = {"SHORT_PUT_DELTA": {"min": 0.05, "max": 0.4, "increment": 0.05},
            "STOP_LOSS_PCT": {"min": 100, "max": 300, "increment": 50}}
    started = start(live, body([live.strategy], sweep_mode="pareto", grid_params=grid, objectives=TWO,
                               objective_metric=None, objective_direction=None,
                               optuna_params={"n_trials": 24, "population_size": 8, "seed": 3}))
    assert started["total"] == 24
    batch = wait(live, started["batch_id"])
    assert (batch["status"], batch["completed_count"]) == ("completed", 24)
    assert batch["objectives"] == TWO and batch["best_run_id"] is None
    runs = runs_of(live, batch["id"])

    def dominated(a, b):  # b dominates a
        return (b["total_pnl"] >= a["total_pnl"] and b["max_drawdown_pct"] <= a["max_drawdown_pct"]
                and (b["total_pnl"] > a["total_pnl"] or b["max_drawdown_pct"] < a["max_drawdown_pct"]))

    expected = {a["id"] for a in runs if not any(dominated(a, b) for b in runs if b is not a)}
    assert batch["pareto_size"] == len(expected)
    front = live.get(f"/api/sweeps/{batch['id']}/pareto").json()
    assert {r["id"] for r in front["front"]} == expected
    assert all(front["ranks"][str(i)] == 0 for i in expected)
    assert {r["id"] for r in live.get(f"/api/runs?batch_id={batch['id']}&pareto_only=1").json()["runs"]} == expected


def test_pareto_needs_a_budget_above_the_population(live):
    response = live.post("/api/sweeps", json=body(
        [live.strategy], sweep_mode="pareto", objectives=TWO, objective_metric=None, objective_direction=None,
        grid_params={"SHORT_PUT_DELTA": {"min": 0.05, "max": 0.5, "increment": 0.05},
                     "STOP_LOSS_PCT": {"min": 100, "max": 300, "increment": 50}},
        optuna_params={"n_trials": 30, "population_size": 50}))
    assert response.status_code == 422 and "2 x population_size" in detail_text(response)


# ---------------------------------------------------------------------------
# Control through the API, deletion, progress, WebSocket
# ---------------------------------------------------------------------------


def test_control_and_delete_rules(live):
    db = live.db
    batch = db.create_sweep_batch(name="orphan", strategy_ids=[live.strategy], sweep_mode="grid",
                                  objective_metric="total_pnl", objective_direction="maximize", budget_pct=100,
                                  overwrite_existing=False, concurrency=1, total_combinations=3)
    db.update_sweep_batch_status(batch, "running")
    db.update_sweep_batch_status(batch, "paused")
    delete = live.delete(f"/api/sweeps/{batch}")
    assert delete.status_code == 409 and "Cancel it first" in delete.json()["detail"]   # OPT-M1
    resume = live.post(f"/api/sweeps/{batch}/control", json={"action": "resume"})
    assert resume.status_code == 409 and "not running in this server process" in resume.json()["detail"]
    cancel = live.post(f"/api/sweeps/{batch}/control", json={"action": "cancel"})
    assert cancel.json() == {"success": True, "status": "cancelled"}
    again = live.post(f"/api/sweeps/{batch}/control", json={"action": "pause"})
    assert again.status_code == 409 and "cancelled" in again.json()["detail"]
    assert live.post("/api/sweeps/999/control", json={"action": "cancel"}).status_code == 404
    assert live.delete(f"/api/sweeps/{batch}").status_code == 200


def test_restart_continues_an_interrupted_sweep_through_the_api(live):
    """POST /control {action: restart} on a sweep a server stop closed: the same
    batch runs again, its stored candidates reused, and the queue no longer
    offers a resume once it is running."""
    db = live.db
    batch = db.create_sweep_batch(
        name="crashed", strategy_ids=[live.strategy], sweep_mode="grid",
        objective_metric="total_pnl", objective_direction="maximize", budget_pct=100,
        overwrite_existing=False, concurrency=1, total_combinations=3,
        request={"strategy_ids": [live.strategy], "sweep_mode": "grid",
                 "objectives": [{"metric": "total_pnl", "direction": "maximize"}],
                 "grid_params": {"SHORT_PUT_DELTA": {"values": [0.1, 0.2, 0.3]}}},
    )
    db.update_sweep_batch_status(batch, "running")
    db.set_batch_progress(batch, total=3, completed=1)
    db.update_sweep_batch_status(batch, "cancelled")
    db.mark_batch_interrupt(batch, "shutdown")

    called = live.post(f"/api/sweeps/{batch}/control", json={"action": "restart"})
    assert called.status_code == 200 and called.json() == {"success": True, "status": "queued"}
    body = live.get(f"/api/sweeps/{batch}").json()
    assert body["status"] in ("queued", "running", "completed")
    assert body["interrupt_reason"] is None            # it runs again by choice
    # The remaining candidates are only two: one of the three is already stored.
    assert body["total_combinations"] == 3
    # A sweep without a stored spec cannot be restarted: there is nothing to
    # continue. (A person-cancelled sweep with one can be restarted, which is
    # how "run it again" continues from the cache; the queue only *offers* the
    # button for interrupted sweeps, which carry an interrupt_reason.)
    plain = db.create_sweep_batch(name="hand cancelled", strategy_ids=[live.strategy], sweep_mode="grid",
                                  objective_metric="total_pnl", objective_direction="maximize", budget_pct=100,
                                  overwrite_existing=False, concurrency=1, total_combinations=3)
    db.update_sweep_batch_status(plain, "cancelled")
    refused = live.post(f"/api/sweeps/{plain}/control", json={"action": "restart"})
    assert refused.status_code == 409 and "no stored settings" in refused.json()["detail"]


def test_progress_eta_uses_the_backtest_rate_not_cache_hits(live):
    db = live.db
    batch = db.create_sweep_batch(name="p", strategy_ids=[live.strategy], sweep_mode="grid",
                                  objective_metric="total_pnl", objective_direction="maximize", budget_pct=100,
                                  overwrite_existing=False, concurrency=1, total_combinations=10)
    db.update_sweep_batch_status(batch, "running")
    db.conn.execute("UPDATE sweep_batches SET started_at = datetime('now', '-100 seconds') || '+00:00' "
                    "WHERE id = ?", (batch,))
    db.conn.execute("UPDATE sweep_batches SET started_at = replace(started_at, ' ', 'T') WHERE id = ?", (batch,))
    db.conn.commit()
    db.set_batch_progress(batch, completed=0, skipped=4, failed=0)
    # Only cache hits so far: no backtest rate yet, so no ETA (not 4 of 10 in 100 s).
    assert live.get(f"/api/sweeps/{batch}/progress").json()["eta_seconds"] is None
    db.set_batch_progress(batch, completed=2, skipped=2, failed=1)
    progress = live.get(f"/api/sweeps/{batch}/progress").json()
    # 3 backtests (completed + failed) in ~100 s; the 5 remaining candidates at that rate.
    # The instant cache hits do not make the backtests look faster (SWP-5).
    assert progress["requests_per_second"] == pytest.approx(0.03, abs=0.005)
    assert progress["eta_seconds"] == pytest.approx(5 / 0.03, rel=0.06)
    db.update_sweep_batch_status(batch, "completed")
    assert live.get(f"/api/sweeps/{batch}/progress").json()["eta_seconds"] is None


def test_websocket_receives_sweep_events(live):
    with live.websocket_connect("/ws") as ws:
        assert ws.receive_json()["type"] == "hello"
        ws.send_text("ping")
        assert ws.receive_json() == {"type": "pong"}
        batch_id = start(live, body([live.strategy], grid_params={"SHORT_PUT_DELTA": {"values": [0.1]}}))["batch_id"]
        events = []
        with ThreadPoolExecutor(1) as pool:
            while not any(e.get("type") == "sweep_status" and e.get("status") in TERMINAL for e in events):
                events.append(pool.submit(ws.receive_json).result(timeout=10))
    statuses = [e["status"] for e in events if e["type"] == "sweep_status"]
    assert statuses == ["running", "completed"]
    assert all(e["batch_id"] == batch_id for e in events)
    assert any(e["type"] == "sweep_progress" and e["completed"] == 1 for e in events)


def test_lifespan_shutdown_stops_running_sweeps(tmp_path, monkeypatch):
    """A server shutdown abandons in-flight previews and records why."""
    import asyncio

    from fastapi.testclient import TestClient

    from backend.database import Database

    class Slow(ParamPlatform):
        async def preview_results(self, source_hash):
            await asyncio.sleep(30)

    database = Database(tmp_path / "shutdown.db")
    database.initialize()
    platform = Slow()
    monkeypatch.setattr(main, "db", database)
    monkeypatch.setattr(main.optimizer_manager, "db", database)
    monkeypatch.setattr(main.optimizer_manager, "_generate_code", fake_generate)
    with TestClient(main.app) as client:
        monkeypatch.setattr(main.app.state, "api_client", platform)
        uuid = make_strategy(database)
        batch_id = start(client, body([uuid]))["batch_id"]
        deadline = time.monotonic() + 5
        while not platform.submitted and time.monotonic() < deadline:
            time.sleep(0.01)
        assert platform.submitted
    reopened = Database(tmp_path / "shutdown.db")
    batch = reopened.get_sweep_batch(batch_id)
    assert batch["status"] == "cancelled" and "server shut down" in batch["error_message"]
    assert platform.abandoned == ["h1"]
    reopened.close()


def test_strategy_combinations_are_independent_of_value_order(live):
    """Values lists are deduplicated and sorted, so equal requests plan equal spaces."""
    a = start(live, body([live.strategy], grid_params={"SHORT_PUT_DELTA": {"values": [0.3, 0.1, 0.1, 0.2]}}))
    assert a["search_space"] == 3 and a["total"] == 3
    wait(live, a["batch_id"])
    sent = sorted(p["SHORT_PUT_DELTA"] for p in live.platform.submitted_params())
    assert sent == [0.1, 0.2, 0.3]
    assert list(itertools.islice(sent, 1)) == [0.1]
