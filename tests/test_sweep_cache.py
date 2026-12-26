"""Result cache and batch membership of sweeps.

A stored run is served from cache only when it completed, on the same kind of
backend (live vs mock), for exactly the same generated code, with the current
metric formulas. Cached runs belong to every batch that used them.
"""

import asyncio

import pytest

from backend.database import Database
from backend.metrics import METRICS_VERSION
from backend.optimizers.manager import OptimizerManager, SweepSpec
from packages.zerodtespx_api.dtespx_client.mock import MockDteSpxClient
from sweep_fakes import ParamPlatform, fake_generate, make_batch, make_strategy, pnl_of

MAX = [{"metric": "total_pnl", "direction": "maximize"}]
VALUES = (0.1, 0.2, 0.3)


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "cache.db")
    database.initialize()
    yield database
    database.close()


def make_manager(db, client, generate=fake_generate):
    manager = OptimizerManager(api_client_factory=lambda: client, db=db)
    manager._generate_code = generate
    return manager


def spec(uuid, grid=None, objectives=MAX, **kwargs):
    return SweepSpec(strategy_ids=[uuid], sweep_mode="grid", objectives=objectives,
                     grid_params=grid or {"SHORT_PUT_DELTA": {"values": list(VALUES)}}, **kwargs)


def sweep(manager, db, uuid, **kwargs):
    batch = make_batch(db, [uuid], objectives=kwargs.get("objectives"))
    asyncio.run(asyncio.wait_for(manager.execute(batch, spec(uuid, **kwargs)), 10))
    return batch, db.get_sweep_batch(batch)


def members(db, batch):
    return {row["run_id"]: row for row in db.get_batch_runs(batch)}


def test_rerun_is_served_from_cache_and_belongs_to_the_new_batch(db):
    platform = ParamPlatform()
    manager = make_manager(db, platform)
    uuid = make_strategy(db)
    first, row1 = sweep(manager, db, uuid)
    second, row2 = sweep(manager, db, uuid)
    assert platform.calls == 3
    assert (row1["completed_count"], row1["skipped_count"]) == (3, 0)
    assert (row2["status"], row2["completed_count"], row2["skipped_count"]) == ("completed", 0, 3)
    assert set(members(db, second)) == set(members(db, first))
    assert all(m["cached"] == 1 for m in members(db, second).values())
    assert all(m["cached"] == 0 for m in members(db, first).values())
    assert row2["best_run_id"] == row1["best_run_id"]
    assert row2["best_score"] == pytest.approx(pnl_of({**_base(), "SHORT_PUT_DELTA": 0.3}))
    assert [r["id"] for r in db.get_batch_member_runs(second)] == sorted(members(db, first))


def _base():
    return {"STOP_LOSS_PCT": 200, "VIX_MIN": 12}


def test_failed_rows_are_retried(db):
    """MET-9 / OPT-1: a failure (platform error, not logged in, ...) is never a cache hit."""
    uuid = make_strategy(db)
    broken = ParamPlatform(fail_when=lambda p: True)
    _, row1 = sweep(make_manager(db, broken), db, uuid)
    assert row1["status"] == "failed"

    healthy = ParamPlatform()
    second, row2 = sweep(make_manager(db, healthy), db, uuid)
    assert healthy.calls == 3
    assert (row2["status"], row2["completed_count"], row2["skipped_count"]) == ("completed", 3, 0)
    runs = db.get_batch_member_runs(second)
    assert [r["status"] for r in runs] == ["completed"] * 3
    assert db.conn.execute("SELECT COUNT(*) FROM backtest_runs").fetchone()[0] == 3  # retried in place


def test_mock_results_are_never_served_to_live_and_back(db):
    """OPT-1: synthetic mock numbers must not block real backtests (and vice versa)."""
    uuid = make_strategy(db)
    mock_batch, mock_row = sweep(make_manager(db, MockDteSpxClient()), db, uuid)
    assert mock_row["data_source"] == "mock" and mock_row["completed_count"] == 3

    live = ParamPlatform()
    live_batch, live_row = sweep(make_manager(db, live), db, uuid)
    assert live.calls == 3 and live_row["skipped_count"] == 0 and live_row["data_source"] == "live"
    assert {r["data_source"] for r in db.get_batch_member_runs(live_batch)} == {"live"}
    assert {r["data_source"] for r in db.get_batch_member_runs(mock_batch)} == {"mock"}

    _, mock_again = sweep(make_manager(db, MockDteSpxClient()), db, uuid)
    assert (mock_again["completed_count"], mock_again["skipped_count"]) == (0, 3)


def test_generator_change_reruns_instead_of_serving_stale_results(db):
    """OPT-3 / MET-V3: the cache key includes the generated code's fingerprint;
    the volatile "# Generated:" timestamp does not count."""
    uuid = make_strategy(db)
    platform = ParamPlatform()
    _, row1 = sweep(make_manager(db, platform), db, uuid)
    _, same_code = sweep(make_manager(db, platform), db, uuid)  # new timestamps only
    assert same_code["skipped_count"] == 3 and platform.calls == 3

    fixed = make_manager(db, platform, generate=lambda s, t, p: fake_generate(s, t, p, variant="v2"))
    batch, row2 = sweep(fixed, db, uuid)
    assert platform.calls == 6 and (row2["completed_count"], row2["skipped_count"]) == (3, 0)
    runs = db.get_batch_member_runs(batch, light=False)
    assert all("generator variant v2" in r["starlark_code"] for r in runs)
    assert len({r["code_fingerprint"] for r in runs}) == 3


def test_integral_floats_and_ints_share_one_result(db):
    """OPT-10: VIX_MIN 12 (values list) and 12.0 (range) are the same backtest."""
    uuid = make_strategy(db)
    platform = ParamPlatform()
    manager = make_manager(db, platform)
    _, row1 = sweep(manager, db, uuid, grid={"VIX_MIN": {"values": [12, 13]}})
    _, row2 = sweep(manager, db, uuid, grid={"VIX_MIN": {"min": 12.0, "max": 13.0, "increment": 1.0}})
    assert platform.calls == 2 and row2["skipped_count"] == 2
    assert [type(p["VIX_MIN"]) for p in platform.submitted_params()] == [int, int]  # ints, not 12.0


def test_failed_overwrite_keeps_the_good_result(db):
    """OPT-9: an overwrite re-run that fails never destroys a completed result."""
    uuid = make_strategy(db)
    first, _ = sweep(make_manager(db, ParamPlatform()), db, uuid)
    good = {r["id"]: r["total_pnl"] for r in db.get_batch_member_runs(first)}

    broken = ParamPlatform(fail_when=lambda p: True)
    second, row2 = sweep(make_manager(db, broken), db, uuid, overwrite_existing=True)
    assert broken.calls == 3  # overwrite really re-ran them
    runs = db.get_batch_member_runs(second)
    assert {r["id"]: r["total_pnl"] for r in runs} == good
    assert all(r["status"] == "completed" for r in runs)
    assert all(m["cached"] == 1 for m in members(db, second).values())  # kept earlier results
    assert row2["best_run_id"] in good


def test_successful_overwrite_updates_in_place_and_keeps_membership(db):
    uuid = make_strategy(db)
    platform = ParamPlatform()
    first, _ = sweep(make_manager(db, platform), db, uuid)
    second, row2 = sweep(make_manager(db, platform), db, uuid, overwrite_existing=True)
    assert platform.calls == 6 and row2["completed_count"] == 3
    assert set(members(db, first)) == set(members(db, second))  # same rows, both batches
    assert all(m["cached"] == 0 for m in members(db, second).values())


def test_cached_objective_equals_fresh_objective(db):
    """OPT-8: one source for the score (the persisted row), in percent."""
    uuid = make_strategy(db)
    objectives = [{"metric": "win_rate", "direction": "maximize"}]
    manager = make_manager(db, ParamPlatform())
    first, row1 = sweep(manager, db, uuid, objectives=objectives)
    second, row2 = sweep(manager, db, uuid, objectives=objectives)
    fresh = sorted(m["objective_values_json"] for m in members(db, first).values())
    cached = sorted(m["objective_values_json"] for m in members(db, second).values())
    assert fresh == cached == ["[40.0]", "[50.0]", "[60.0]"]
    assert row1["best_score"] == row2["best_score"] == pytest.approx(60.0)


def test_rows_from_older_metric_formulas_are_rerun(db):
    uuid = make_strategy(db)
    platform = ParamPlatform()
    sweep(make_manager(db, platform), db, uuid)
    db.conn.execute("UPDATE backtest_runs SET metrics_version = ?", (METRICS_VERSION - 1,))
    db.conn.commit()
    _, row = sweep(make_manager(db, platform), db, uuid)
    assert platform.calls == 6 and row["completed_count"] == 3
    versions = {r[0] for r in db.conn.execute("SELECT metrics_version FROM backtest_runs")}
    assert versions == {METRICS_VERSION}


def test_legacy_runs_are_backfilled_into_batch_membership(tmp_path):
    path = tmp_path / "legacy.db"
    database = Database(path)
    database.initialize()
    uuid = make_strategy(database)
    batch = make_batch(database, [uuid])
    run_id = database.save_backtest_run(
        batch_id=batch, param_hash="legacy", strategy_id="sweep-orb", params={"SHORT_PUT_DELTA": 0.1},
        starlark_code="# legacy", status="completed", metrics={"total_pnl": 5}, data_source="live")
    database.conn.execute("DELETE FROM batch_runs")  # as stored before membership existed
    database.conn.commit()
    database.close()

    reopened = Database(path)
    reopened.initialize()
    assert [r["run_id"] for r in reopened.get_batch_runs(batch)] == [run_id]
    reopened.close()


def test_mock_results_depend_on_the_parameters(db):
    """OPT-18: the offline mock is a deterministic function of the code, so
    optimizers can be exercised offline (it used to return one constant)."""
    uuid = make_strategy(db)
    batch, _ = sweep(make_manager(db, MockDteSpxClient()), db, uuid)
    pnl = {r["params_json"]: r["total_pnl"] for r in db.get_batch_member_runs(batch)}
    assert len(set(pnl.values())) == 3

    async def preview(source):
        client = MockDteSpxClient()
        started = await client.preview_strategy(source=source)
        return (await client.preview_results(started.source_hash)).metrics

    params = {"SHORT_PUT_DELTA": 0.2}
    first = asyncio.run(preview(fake_generate("s", "orb", params)))
    later = asyncio.run(preview(fake_generate("s", "orb", params)))  # new "# Generated:" stamp
    assert first == later
