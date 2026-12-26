"""Sweeps check definitions with the generator's source of truth, and seeds stay in range.

* A strategy whose *stored* definition ``param_catalog.validate_definition``
  refuses (a row saved before validation covered structures and wings) is
  refused at planning time with a readable 422, instead of failing every
  candidate later.
* A candidate the validator refuses (a swept SHORT_DELTA_STOP at or below the
  short delta) becomes a failed run with the reasons and is never sent to the
  platform; the other candidates run normally.
* Multi-strategy optuna/pareto sweeps derive per-strategy seeds inside
  numpy/Optuna's 0..2**32-1 range (a user seed of 2**32-1 used to crash the
  second strategy's sampler).
* Restart recovery: batches of a just-killed process are reported as pending
  and closed once their heartbeat is stale (the documented delay).
"""

import time

import pytest

from backend import main
from backend.database import Database
from backend.optimizers.manager import OptimizerManager
from backend.optimizers.params import SEED_MODULUS, strategy_seed
from sweep_fakes import STRATEGY_PARAMS, ParamPlatform, fake_generate, make_batch, make_strategy

TERMINAL = ("completed", "failed", "cancelled")


@pytest.fixture
def live(api, monkeypatch):
    platform = ParamPlatform()
    monkeypatch.setattr(main.app.state, "api_client", platform)
    monkeypatch.setattr(main.app.state, "logged_in", True)
    monkeypatch.setattr(main.optimizer_manager, "_generate_code", fake_generate)
    api.platform = platform
    return api


def body(uuids, **overrides):
    request = {
        "name": "t", "strategy_ids": list(uuids), "sweep_mode": "grid",
        "objective_metric": "total_pnl", "objective_direction": "maximize",
        "grid_params": {"SHORT_PUT_DELTA": {"values": [0.1, 0.2]}},
        "concurrency": 1, "budget_pct": 100,
    }
    request.update(overrides)
    return request


def wait(api, batch_id, timeout=30.0):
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


def test_a_stored_definition_the_generator_refuses_is_rejected_at_planning(live):
    legacy = make_strategy(live.db, strategy_id="legacy-no-structure",
                           params={"SHORT_PUT_DELTA": 0.1, "VIX_MIN": 12})
    good = make_strategy(live.db, strategy_id="good")
    response = live.post("/api/sweeps", json=body([good, legacy]))
    assert response.status_code == 422
    text = " | ".join(item["msg"] for item in response.json()["detail"])
    assert "'legacy-no-structure' cannot be swept" in text and "STRUCTURE is required" in text
    assert live.platform.calls == 0
    assert live.get("/api/sweeps").json() == []


def test_candidates_the_validator_refuses_fail_unbilled(live):
    uuid = make_strategy(live.db, params={**STRATEGY_PARAMS, "SHORT_DELTA_STOP": 0.5})
    response = live.post("/api/sweeps", json=body(
        [uuid], grid_params={"SHORT_DELTA_STOP": {"values": [0.05, 0.5, 0.6]}}))
    assert response.status_code == 200, response.text
    batch = wait(live, response.json()["batch_id"])
    assert batch["status"] == "completed"
    assert (batch["completed_count"], batch["failed_count"]) == (2, 1)
    # Only the two valid candidates reached the platform.
    assert sorted(p["SHORT_DELTA_STOP"] for p in live.platform.submitted_params()) == [0.5, 0.6]
    failed = runs_of(live, batch["id"], status="failed")
    assert len(failed) == 1 and failed[0]["params"]["SHORT_DELTA_STOP"] == 0.05
    message = failed[0]["error_message"]
    assert message.startswith("Invalid definition for these parameters (not sent to the platform): ")
    assert "SHORT_DELTA_STOP=0.05" in message


def test_a_sweep_whose_every_candidate_is_invalid_fails_with_the_reason(live):
    uuid = make_strategy(live.db, params={**STRATEGY_PARAMS, "SHORT_DELTA_STOP": 0.5})
    response = live.post("/api/sweeps", json=body(
        [uuid], grid_params={"SHORT_DELTA_STOP": {"values": [0.02, 0.05]}}))
    assert response.status_code == 200, response.text
    batch = wait(live, response.json()["batch_id"])
    assert batch["status"] == "failed" and batch["failed_count"] == 2
    assert "Invalid definition" in batch["error_message"] and live.platform.calls == 0


def test_strategy_seed_stays_in_numpy_range():
    assert strategy_seed(7, 0) == 7 and strategy_seed(7, 3) == 10
    top = SEED_MODULUS - 1
    assert strategy_seed(top, 0) == top
    assert strategy_seed(top, 1) == 0 and strategy_seed(top, 5) == 4
    assert all(0 <= strategy_seed(top, i) < SEED_MODULUS for i in range(50))


@pytest.mark.parametrize("mode, extra", [
    ("optuna", {"optuna_params": {"n_trials": 3, "seed": 2 ** 32 - 1}}),
    ("pareto", {"optuna_params": {"n_trials": 4, "seed": 2 ** 32 - 1, "population_size": 2},
                "objectives": [{"metric": "total_pnl", "direction": "maximize"},
                               {"metric": "max_drawdown_pct", "direction": "minimize"}],
                "objective_metric": None, "objective_direction": None}),
    ("genetic", {"genetic_params": {"population_size": 2, "generations": 2, "n_trials": 4, "seed": 2 ** 32 - 1}}),
])
def test_multi_strategy_sweeps_accept_the_largest_seed(live, mode, extra):
    first = make_strategy(live.db, strategy_id="seed-a")
    second = make_strategy(live.db, strategy_id="seed-b")
    request = body([first, second], sweep_mode=mode, budget_pct=None,
                   grid_params={"SHORT_PUT_DELTA": {"values": [0.1, 0.15, 0.2, 0.25]}}, **extra)
    request = {k: v for k, v in request.items() if v is not None}
    response = live.post("/api/sweeps", json=request)
    assert response.status_code == 200, response.text
    batch = wait(live, response.json()["batch_id"])
    assert batch["status"] == "completed", batch["error_message"]
    assert batch["optimizer_params"]["optuna_params" if mode != "genetic" else "genetic_params"]["seed"] == 2 ** 32 - 1
    swept = {run["strategy_id"] for run in runs_of(live, batch["id"])}
    assert swept == {"seed-a", "seed-b"}


def test_restart_recovery_reports_and_later_closes_a_dead_owners_batches(tmp_path):
    db = Database(tmp_path / "recovery.db")
    db.initialize()
    try:
        uuid = make_strategy(db)
        running = make_batch(db, [uuid], name="r")
        db.update_sweep_batch_status(running, "running")
        db.claim_sweep_batch(running, "pid1-killed", now=1000.0)

        manager = OptimizerManager(db=db)
        assert manager.RECOVERY_WINDOW_SECONDS == manager.STALE_AFTER_SECONDS + manager.ORPHAN_CHECK_SECONDS
        now = 1000.0 + 10
        assert manager.recover_orphans(now=now) == []          # fresh heartbeat: cannot tell it is dead
        assert manager.pending_foreign_batches(now=now) == [(running, manager.STALE_AFTER_SECONDS - 10)]
        stale = 1000.0 + manager.STALE_AFTER_SECONDS
        assert manager.pending_foreign_batches(now=stale) == []
        assert manager.recover_orphans(now=stale) == [running]
        assert db.get_sweep_batch(running)["status"] == "failed"
    finally:
        db.close()
