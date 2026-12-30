"""Sweep lifecycle: the run lock, pause/resume/cancel, abandon, recovery, outcomes.

The manager runs against :class:`sweep_fakes.ParamPlatform` (the preview
protocol with parameter-dependent results); ``gate`` holds results on the
"platform" so tests can act while a candidate is in flight.
"""

import asyncio
from functools import partial
from types import SimpleNamespace

import pytest

from backend.database import Database
from backend.optimizers.manager import OptimizerManager, PreviewFailed, SweepControlError, SweepSpec, _Control
from packages.zerodtespx_api.dtespx_client.exceptions import ApiError, RateLimitError
from sweep_fakes import ParamPlatform, fake_generate, make_batch, make_strategy

MAX = [{"metric": "total_pnl", "direction": "maximize"}]


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "lifecycle.db")
    database.initialize()
    yield database
    database.close()


def make_manager(db, platform):
    manager = OptimizerManager(api_client_factory=lambda: platform, db=db)
    manager._generate_code = fake_generate
    return manager


def spec(uuid, values=(0.1, 0.2, 0.3), mode="grid", **kwargs):
    return SweepSpec(strategy_ids=[uuid], sweep_mode=mode, objectives=MAX,
                     grid_params={"SHORT_PUT_DELTA": {"values": list(values)}}, **kwargs)


async def until(predicate, timeout=5.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.005)


def status(db, batch_id):
    return db.get_sweep_batch(batch_id)["status"]


# ---------------------------------------------------------------------------
# Lock ownership (OPT-2 / UI-V2)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cancelling_a_queued_sweep_keeps_the_running_sweeps_lock(db):
    gate = asyncio.Event()
    platform = ParamPlatform(gate=gate)
    manager = make_manager(db, platform)
    uuid = make_strategy(db)
    a, b, c = (make_batch(db, [uuid], name=n) for n in "abc")
    task_a = manager.start_sweep(a, spec(uuid))
    task_b = manager.start_sweep(b, spec(uuid, values=(0.25,)))
    task_c = manager.start_sweep(c, spec(uuid, values=(0.35, 0.4)))
    await until(lambda: platform.inflight == 1)
    assert [status(db, x) for x in (a, b, c)] == ["running", "queued", "queued"]

    await manager.cancel_sweep(b)
    assert task_b.done() and status(db, b) == "cancelled"
    assert manager._run_lock.locked()  # still held by a
    await asyncio.sleep(0.05)
    assert status(db, c) == "queued"    # c still waits behind a
    assert platform.calls == 1          # nothing else started on the platform

    gate.set()
    await asyncio.wait_for(asyncio.gather(task_a, task_c), 10)
    assert (status(db, a), status(db, c)) == ("completed", "completed")
    assert platform.max_inflight == 1   # never two sweeps at once
    assert platform.calls == 5
    assert db.get_batch_member_runs(b) == []
    assert not manager._run_lock.locked()
    assert manager.active_sweeps == {} and manager._controls == {}


@pytest.mark.asyncio
async def test_cancel_all_queued_then_running(db):
    gate = asyncio.Event()
    platform = ParamPlatform(gate=gate)
    manager = make_manager(db, platform)
    uuid = make_strategy(db)
    batches = [make_batch(db, [uuid], name=str(i)) for i in range(4)]
    tasks = [manager.start_sweep(b, spec(uuid, values=(0.1 + i / 100,))) for i, b in enumerate(batches)]
    await until(lambda: platform.inflight == 1)
    for b in reversed(batches):  # "Cancel all": queued ones first, then the running one
        await manager.cancel_sweep(b)
    await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 10)
    assert [status(db, b) for b in batches] == ["cancelled"] * 4
    assert not manager._run_lock.locked()
    assert platform.calls == 1 and platform.abandoned == ["h1"]


@pytest.mark.asyncio
async def test_cancel_before_the_task_ever_ran(db):
    manager = make_manager(db, ParamPlatform())
    uuid = make_strategy(db)
    batch = make_batch(db, [uuid])
    task = manager.start_sweep(batch, spec(uuid))
    await manager.cancel_sweep(batch)  # no await between start and cancel
    assert task.done() and status(db, batch) == "cancelled"
    assert manager._controls == {} and manager.active_sweeps == {}
    assert not manager._run_lock.locked()


# ---------------------------------------------------------------------------
# Pause / resume (OPT-7, UI-3, MET-17)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pause_starts_nothing_new_and_resume_continues(db):
    gate = asyncio.Event()
    platform = ParamPlatform(gate=gate)
    manager = make_manager(db, platform)
    uuid = make_strategy(db)
    batch = make_batch(db, [uuid])
    task = manager.start_sweep(batch, spec(uuid))
    await until(lambda: platform.inflight == 1)
    started_at = db.get_sweep_batch(batch)["started_at"]

    assert await manager.control_sweep(batch, "pause") == "paused"
    assert db.get_sweep_batch(batch)["paused_at"]
    gate.set()  # the candidate already on the platform finishes
    await until(lambda: db.get_sweep_batch(batch)["completed_count"] == 1)
    await asyncio.sleep(0.15)
    assert platform.calls == 1 and status(db, batch) == "paused"
    with pytest.raises(SweepControlError) as exc:
        await manager.pause_sweep(batch)
    assert exc.value.status_code == 409

    assert await manager.control_sweep(batch, "resume") == "running"
    await asyncio.wait_for(task, 10)
    row = db.get_sweep_batch(batch)
    assert row["status"] == "completed" and platform.calls == 3
    assert row["started_at"] == started_at          # a resume is not a restart
    assert row["paused_at"] is None and row["paused_seconds"] >= 0.1


@pytest.mark.asyncio
async def test_cancel_a_paused_sweep(db):
    gate = asyncio.Event()
    platform = ParamPlatform(gate=gate)
    manager = make_manager(db, platform)
    uuid = make_strategy(db)
    batch, after = make_batch(db, [uuid]), make_batch(db, [uuid])
    task = manager.start_sweep(batch, spec(uuid))
    task_after = manager.start_sweep(after, spec(uuid, values=(0.4,)))
    await until(lambda: platform.inflight == 1)
    await manager.pause_sweep(batch)
    gate.set()
    await until(lambda: db.get_sweep_batch(batch)["completed_count"] == 1)
    await manager.cancel_sweep(batch)
    assert task.done() and status(db, batch) == "cancelled"
    await asyncio.wait_for(task_after, 10)  # the lock was released for the next sweep
    assert status(db, after) == "completed"
    assert db.get_sweep_batch(batch)["paused_at"] is None


def test_active_clock_excludes_paused_time():
    async def scenario():
        control = _Control()
        start = control.active_clock()
        control.pause()
        await asyncio.sleep(0.2)
        control.resume()
        return control.active_clock() - start

    assert asyncio.run(scenario()) < 0.15


@pytest.mark.asyncio
async def test_invalid_transitions_are_409_and_change_nothing(db):
    manager = make_manager(db, ParamPlatform())
    uuid = make_strategy(db)
    done = make_batch(db, [uuid])
    db.update_sweep_batch_status(done, "completed")
    failed = make_batch(db, [uuid])
    db.update_sweep_batch_status(failed, "failed", error_message="boom")
    queued = make_batch(db, [uuid])          # queued, but no task in this process
    orphan = make_batch(db, [uuid])
    db.update_sweep_batch_status(orphan, "running")

    cases = [("pause", done), ("resume", done), ("cancel", done), ("pause", failed), ("cancel", failed),
             ("pause", queued), ("resume", queued), ("resume", orphan), ("pause", orphan)]
    for action, batch in cases:
        with pytest.raises(SweepControlError) as exc:
            await manager.control_sweep(batch, action)
        assert exc.value.status_code == 409, (action, batch)
        assert exc.value.detail
    assert status(db, done) == "completed"
    assert (status(db, failed), db.get_sweep_batch(failed)["error_message"]) == ("failed", "boom")

    with pytest.raises(SweepControlError) as exc:
        await manager.control_sweep(9999, "pause")
    assert exc.value.status_code == 404
    with pytest.raises(SweepControlError) as exc:
        await manager.control_sweep(done, "explode")
    assert exc.value.status_code == 422

    # An orphaned active batch can always be cancelled.
    assert await manager.control_sweep(orphan, "cancel") == "cancelled"
    assert await manager.control_sweep(queued, "cancel") == "cancelled"


# ---------------------------------------------------------------------------
# Abandon in-flight previews (OPT-M4)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cancel_running_abandons_the_preview_and_records_nothing(db):
    gate = asyncio.Event()
    platform = ParamPlatform(gate=gate)
    manager = make_manager(db, platform)
    uuid = make_strategy(db)
    batch, after = make_batch(db, [uuid]), make_batch(db, [uuid])
    task = manager.start_sweep(batch, spec(uuid))
    task_after = manager.start_sweep(after, spec(uuid, values=(0.4,)))
    await until(lambda: platform.inflight == 1)

    await manager.cancel_sweep(batch)
    assert task.done() and status(db, batch) == "cancelled"
    assert platform.abandoned == ["h1"]
    assert db.get_batch_member_runs(batch) == []
    assert db.conn.execute("SELECT COUNT(*) FROM backtest_runs WHERE status = 'failed'").fetchone()[0] == 0

    gate.set()
    await asyncio.wait_for(task_after, 10)
    assert status(db, after) == "completed"


class SlowAbandonPlatform(ParamPlatform):
    """abandon_preview takes a while (or fails), like a slow platform."""

    def __init__(self, fail=False, **kwargs):
        super().__init__(**kwargs)
        self.fail = fail
        self.abandon_finished = []

    async def abandon_preview(self, source_hash):
        self.abandoned.append(source_hash)
        await asyncio.sleep(0.05)
        if self.fail:
            raise ConnectionError("platform unreachable")
        self.abandon_finished.append(source_hash)


@pytest.mark.asyncio
async def test_a_second_cancel_does_not_interrupt_the_abandon_request(db):
    platform = SlowAbandonPlatform(gate=asyncio.Event())
    manager = make_manager(db, platform)
    uuid = make_strategy(db)
    batch = make_batch(db, [uuid])
    task = manager.start_sweep(batch, spec(uuid))
    await until(lambda: platform.inflight == 1)
    first = asyncio.ensure_future(manager.cancel_sweep(batch))
    await until(lambda: platform.abandoned == ["h1"])
    task.cancel()  # impatient second cancel while the abandon is in flight
    await asyncio.wait_for(first, 10)
    await until(lambda: platform.abandon_finished == ["h1"])
    assert status(db, batch) == "cancelled" and not manager._run_lock.locked()


@pytest.mark.asyncio
async def test_a_failing_abandon_does_not_block_cancel(db, caplog):
    platform = SlowAbandonPlatform(fail=True, gate=asyncio.Event())
    manager = make_manager(db, platform)
    uuid = make_strategy(db)
    batch = make_batch(db, [uuid])
    manager.start_sweep(batch, spec(uuid))
    await until(lambda: platform.inflight == 1)
    with caplog.at_level("WARNING"):
        await manager.cancel_sweep(batch)
        await until(lambda: not manager._abandon_tasks)
    assert status(db, batch) == "cancelled"
    assert "platform unreachable" in caplog.text


class StuckPlatform(ParamPlatform):
    """Every poll says "still queued"."""

    async def preview_results(self, source_hash):
        return SimpleNamespace(status="processing", covered_days=0, total_sessions=10,
                               exec_status="queued", metrics={}, trades=[], raw=None)


@pytest.mark.asyncio
async def test_preview_timeout_abandons_and_fails_the_candidate(db):
    platform = StuckPlatform()
    manager = make_manager(db, platform)
    manager.preview_timeout = 0.05
    manager._wait_for_preview = partial(OptimizerManager._wait_for_preview, manager, poll_interval=0)
    uuid = make_strategy(db)
    batch = make_batch(db, [uuid])
    await asyncio.wait_for(manager.start_sweep(batch, spec(uuid, values=(0.1,))), 10)
    assert platform.abandoned == ["h1"]
    row = db.get_sweep_batch(batch)
    assert row["status"] == "failed" and "timed out" in row["error_message"]
    (run,) = db.get_batch_member_runs(batch)
    assert run["status"] == "failed" and "timed out" in run["error_message"]


# ---------------------------------------------------------------------------
# Outcomes (OPT-M3) and login (OPT-1)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_every_candidate_failing_marks_the_sweep_failed(db):
    platform = ParamPlatform(fail_when=lambda p: True)
    manager = make_manager(db, platform)
    uuid = make_strategy(db)
    batch = make_batch(db, [uuid])
    await asyncio.wait_for(manager.start_sweep(batch, spec(uuid)), 10)
    row = db.get_sweep_batch(batch)
    assert row["status"] == "failed"
    assert "All 3 candidate(s) failed" in row["error_message"]
    assert "synthetic platform error" in row["error_message"]
    assert (row["completed_count"], row["failed_count"]) == (0, 3)
    assert row["best_run_id"] is None


@pytest.mark.asyncio
async def test_some_failures_still_complete(db):
    platform = ParamPlatform(fail_when=lambda p: p["SHORT_PUT_DELTA"] == 0.3)
    manager = make_manager(db, platform)
    uuid = make_strategy(db)
    batch = make_batch(db, [uuid])
    await asyncio.wait_for(manager.start_sweep(batch, spec(uuid)), 10)
    row = db.get_sweep_batch(batch)
    assert (row["status"], row["completed_count"], row["failed_count"]) == ("completed", 2, 1)
    best = db.get_backtest_run(row["best_run_id"])
    assert best["params_json"] and '"SHORT_PUT_DELTA": 0.2' in best["params_json"]


@pytest.mark.asyncio
async def test_not_logged_in_fails_without_recording_runs(db):
    manager = OptimizerManager(api_client_factory=lambda: None, db=db)
    manager._generate_code = fake_generate
    uuid = make_strategy(db)
    batch = make_batch(db, [uuid])
    await asyncio.wait_for(manager.start_sweep(batch, spec(uuid)), 10)
    row = db.get_sweep_batch(batch)
    assert row["status"] == "failed" and "Not logged in" in row["error_message"]
    assert db.conn.execute("SELECT COUNT(*) FROM backtest_runs").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_strategy_deleted_while_queued_fails_with_reason(db):
    manager = make_manager(db, ParamPlatform())
    uuid = make_strategy(db)
    batch = make_batch(db, [uuid])
    db.delete_strategy(uuid)
    await asyncio.wait_for(manager.start_sweep(batch, spec(uuid)), 10)
    row = db.get_sweep_batch(batch)
    assert row["status"] == "failed" and "does not exist" in row["error_message"]


# ---------------------------------------------------------------------------
# Concurrency, task references and events (OPT-16)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("concurrency", [1, 2, 4])
async def test_concurrency_bounds_parallel_platform_work(db, concurrency):
    platform = ParamPlatform(delay=0.03)
    manager = make_manager(db, platform)
    uuid = make_strategy(db)
    batch = make_batch(db, [uuid], concurrency=concurrency)
    task = manager.start_sweep(batch, spec(uuid, values=(0.1, 0.15, 0.2, 0.25, 0.3, 0.35, 0.4, 0.45),
                                           concurrency=concurrency))
    assert manager.active_sweeps[batch] is task  # held, so it is never garbage-collected
    await asyncio.wait_for(task, 10)
    assert platform.max_inflight == concurrency
    assert status(db, batch) == "completed" and platform.calls == 8
    assert batch not in manager.active_sweeps


@pytest.mark.asyncio
async def test_events_are_emitted_for_status_and_progress(db):
    events = []
    manager = make_manager(db, ParamPlatform())
    manager.add_listener(events.append)
    manager.add_listener(lambda e: 1 / 0)  # a broken listener does not stop the sweep
    uuid = make_strategy(db)
    batch = make_batch(db, [uuid])
    await asyncio.wait_for(manager.start_sweep(batch, spec(uuid)), 10)
    statuses = [e["status"] for e in events if e["type"] == "sweep_status"]
    assert statuses == ["running", "completed"]
    progress = [e for e in events if e["type"] == "sweep_progress"]
    assert progress[-1]["completed"] == 3 and all(e["batch_id"] == batch for e in events)


# ---------------------------------------------------------------------------
# Restart recovery (OPT-12)
# ---------------------------------------------------------------------------


def test_recover_orphans_closes_active_batches_with_a_reason(db):
    uuid = make_strategy(db)
    running, paused, queued, done = (make_batch(db, [uuid], name=n, total=10) for n in "rpqd")
    db.update_sweep_batch_status(running, "running")
    db.set_batch_progress(running, completed=3, skipped=1, failed=1)
    db.update_sweep_batch_status(paused, "running")
    db.update_sweep_batch_status(paused, "paused")
    db.update_sweep_batch_status(done, "completed")

    manager = OptimizerManager(db=db)
    assert sorted(manager.recover_orphans()) == sorted([running, paused, queued])
    r, p, q, d = (db.get_sweep_batch(b) for b in (running, paused, queued, done))
    assert r["status"] == "failed" and "Interrupted" in r["error_message"] and "5 of 10" in r["error_message"]
    assert p["status"] == "failed" and p["paused_at"] is None
    assert q["status"] == "cancelled" and "before this sweep started" in q["error_message"]
    assert d["status"] == "completed" and d["error_message"] is None
    assert manager.recover_orphans() == []


def test_lifespan_recovers_orphans(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from backend import main

    database = Database(tmp_path / "restart.db")
    database.initialize()
    uuid = make_strategy(database)
    batch = make_batch(database, [uuid])
    database.update_sweep_batch_status(batch, "running")
    monkeypatch.setattr(main, "db", database)
    monkeypatch.setattr(main.optimizer_manager, "db", database)
    with TestClient(main.app) as client:
        body = client.get(f"/api/sweeps/{batch}").json()
        assert body["status"] == "failed" and "Interrupted" in body["error_message"]
        assert client.delete(f"/api/sweeps/{batch}").status_code == 200  # deletable now
        status_body = client.get("/api/system/status").json()
        assert (status_body["active_sweeps"], status_body["queued_sweeps"]) == (0, 0)
    database.close()


# ---------------------------------------------------------------------------
# Several server processes sharing one database (review R1)
# ---------------------------------------------------------------------------


def test_recover_orphans_spares_batches_of_a_live_process(db):
    uuid = make_strategy(db)
    running, queued, legacy = (make_batch(db, [uuid], name=n) for n in "rql")
    db.update_sweep_batch_status(running, "running")
    db.update_sweep_batch_status(legacy, "running")  # no owner: written before ownership existed
    db.claim_sweep_batch(running, "other-process", now=1000.0)
    db.claim_sweep_batch(queued, "other-process", now=1000.0)

    manager = OptimizerManager(db=db)
    fresh = 1000.0 + manager.STALE_AFTER_SECONDS - 1
    assert manager.recover_orphans(now=fresh) == [legacy]
    assert (status(db, running), status(db, queued)) == ("running", "queued")

    stale = 1000.0 + manager.STALE_AFTER_SECONDS
    assert sorted(manager.recover_orphans(now=stale)) == sorted([running, queued])
    assert status(db, running) == "failed" and "stopped" in db.get_sweep_batch(running)["error_message"]
    assert status(db, queued) == "cancelled"


def test_own_batch_without_a_task_is_an_orphan(db):
    uuid = make_strategy(db)
    batch = make_batch(db, [uuid])
    db.update_sweep_batch_status(batch, "running")
    manager = OptimizerManager(db=db)
    db.claim_sweep_batch(batch, manager.owner_token)  # e.g. its task died without closing it
    assert manager.recover_orphans() == [batch]


# ---------------------------------------------------------------------------
# Resuming a sweep a server stop interrupted
# ---------------------------------------------------------------------------


def _interrupted(db, manager, uuid, name="interrupted", total=6):
    """A batch as a server stop leaves it: cancelled, flagged, a stored spec."""
    import json

    values = [round(0.1 + 0.02 * i, 2) for i in range(total)]
    batch = make_batch(db, [uuid], name=name, total=total)
    stored = SweepSpec(strategy_ids=[uuid], sweep_mode="grid", objectives=MAX,
                       grid_params={"SHORT_PUT_DELTA": {"values": values}})
    db.conn.execute("UPDATE sweep_batches SET request_json = ? WHERE id = ?",
                    (json.dumps(stored.resolved().to_json()), batch))
    db.conn.commit()
    db.update_sweep_batch_status(batch, "running")
    db.set_batch_progress(batch, total=total, completed=2, skipped=1)
    db.update_sweep_batch_status(batch, "cancelled")
    manager.mark_interrupted(batch, "orphan")
    return batch


@pytest.mark.asyncio
async def test_a_resume_runs_the_remaining_candidates_from_cache(db):
    uuid = make_strategy(db)
    platform = ParamPlatform()
    manager = make_manager(db, platform)
    batch = _interrupted(db, manager, uuid)

    assert await manager.control_sweep(batch, "restart") == "queued"
    await asyncio.wait_for(manager.active_sweeps[batch], 10)

    # 3 were already served; the resume evaluated the other 3 and billed only them,
    # while the batch's counters keep counting the ones that were stored.
    row = db.get_sweep_batch(batch)
    assert row["status"] == "completed"
    assert (row["completed_count"], row["skipped_count"], row["failed_count"]) == (5, 1, 0)
    assert row["total_combinations"] == 6 and platform.calls == 3
    assert row["interrupt_reason"] is None       # it runs again by choice
    # Only the 3 it ran itself are membership rows: the 3 "already served" are
    # the fixture's stored counts, not stored runs.
    assert db.conn.execute("SELECT COUNT(*) FROM batch_runs WHERE batch_id = ?", (batch,)).fetchone()[0] == 3


@pytest.mark.asyncio
async def test_a_resume_keeps_the_original_start_time(db):
    uuid = make_strategy(db)
    manager = make_manager(db, ParamPlatform())
    batch = _interrupted(db, manager, uuid)
    started = db.get_sweep_batch(batch)["started_at"]
    assert started
    await manager.control_sweep(batch, "restart")
    await asyncio.wait_for(manager.active_sweeps[batch], 10)
    assert db.get_sweep_batch(batch)["started_at"] == started


@pytest.mark.asyncio
async def test_only_an_interrupted_sweep_can_be_resumed(db):
    uuid = make_strategy(db)
    manager = make_manager(db, ParamPlatform())
    plain_cancelled = make_batch(db, [uuid], name="cancelled by hand")
    db.update_sweep_batch_status(plain_cancelled, "cancelled")
    completed = make_batch(db, [uuid], name="done")
    await asyncio.wait_for(manager.start_sweep(completed, spec(uuid)), 10)

    with pytest.raises(SweepControlError) as not_interrupted:
        await manager.resume_sweep(plain_cancelled)
    assert not_interrupted.value.status_code == 409 and "interrupted" in not_interrupted.value.detail
    with pytest.raises(SweepControlError) as done:
        await manager.control_sweep(completed, "restart")
    assert done.value.status_code == 409


@pytest.mark.asyncio
async def test_a_resume_fails_when_its_strategies_are_gone(db):
    uuid = make_strategy(db)
    manager = make_manager(db, ParamPlatform())
    batch = _interrupted(db, manager, uuid)
    db.delete_strategy(uuid)
    with pytest.raises(SweepControlError) as gone:
        await manager.control_sweep(batch, "restart")
    assert gone.value.status_code == 422 and "does not exist" in gone.value.detail


@pytest.mark.asyncio
async def test_a_second_process_leaves_a_live_sweep_alone_and_can_cancel_it(db, tmp_path):
    gate = asyncio.Event()
    platform = ParamPlatform(gate=gate)
    owner = make_manager(db, platform)
    owner.HEARTBEAT_SECONDS = 0.02
    uuid = make_strategy(db)
    batch = make_batch(db, [uuid])
    task = owner.start_sweep(batch, spec(uuid))
    await until(lambda: platform.inflight == 1)
    first_beat = db.get_sweep_batch(batch)["heartbeat_at"]
    assert db.get_sweep_batch(batch)["owner_token"] == owner.owner_token

    other_db = Database(db.db_path)  # a second process: own connection, own manager
    other_db.initialize()
    try:
        other = OptimizerManager(db=other_db)
        assert other.owner_token != owner.owner_token
        assert other.recover_orphans() == []              # alive elsewhere: not touched
        assert status(db, batch) == "running" and not task.done()
        await until(lambda: db.get_sweep_batch(batch)["heartbeat_at"] > first_beat)
        with pytest.raises(SweepControlError) as paused:
            await other.pause_sweep(batch)
        assert paused.value.status_code == 409

        await other.cancel_sweep(batch)                   # closes the row ...
        await asyncio.wait({task}, timeout=5)             # ... and the owner stops its work
        assert task.done()
        assert platform.abandoned == ["h1"]
        row = db.get_sweep_batch(batch)
        assert row["status"] == "cancelled" and "another server process" in row["error_message"]
        assert db.conn.execute("SELECT COUNT(*) FROM backtest_runs").fetchone()[0] == 0
        await until(lambda: owner._heartbeat_task is None)  # idle: the heartbeat stops
        assert not owner._owned
    finally:
        other_db.close()


@pytest.mark.asyncio
async def test_orphan_watch_closes_batches_once_their_owner_goes_stale(db):
    uuid = make_strategy(db)
    batch = make_batch(db, [uuid])
    db.update_sweep_batch_status(batch, "running")
    db.claim_sweep_batch(batch, "crashed-process")      # heartbeat is fresh at start-up
    manager = OptimizerManager(db=db)
    manager.STALE_AFTER_SECONDS = 0.1
    manager.ORPHAN_CHECK_SECONDS = 0.02
    assert manager.recover_orphans() == []
    manager.start_orphan_watch()
    try:
        await until(lambda: status(db, batch) == "failed")
    finally:
        await manager.stop_background_tasks()
    assert manager._orphan_watch_task is None


# ---------------------------------------------------------------------------
# Platform capacity refusals are back-pressure, not failures (review R1)
# ---------------------------------------------------------------------------


class CapacityPlatform(ParamPlatform):
    """Accepts at most ``limit`` active backtests; refuses more like the platform."""

    def __init__(self, limit=1, refusal=None, **kwargs):
        super().__init__(**kwargs)
        self.limit = limit
        self.active = 0
        self.max_active = 0
        self.refusals = 0
        self.refusal = refusal or (lambda: RateLimitError(
            429, "too many", code="too_many_active_backtests", retry_after=0.0))

    async def preview_strategy(self, source=None, **kwargs):
        if self.active >= self.limit:
            self.refusals += 1
            raise self.refusal()
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        return await super().preview_strategy(source=source, **kwargs)

    async def preview_results(self, source_hash):
        try:
            return await super().preview_results(source_hash)
        finally:
            self.active -= 1


@pytest.mark.asyncio
@pytest.mark.parametrize("refusal", [
    None,
    lambda: ApiError(409, "busy", code="too_many_active_backtests"),
])
async def test_capacity_refusals_wait_and_resubmit(db, refusal):
    platform = CapacityPlatform(limit=1, refusal=refusal, delay=0.02)
    manager = make_manager(db, platform)
    manager.CAPACITY_BACKOFF_SECONDS = 0.005
    uuid = make_strategy(db)
    batch = make_batch(db, [uuid], concurrency=3)
    task = manager.start_sweep(batch, spec(uuid, values=(0.1, 0.2, 0.3, 0.4), concurrency=3))
    await asyncio.wait_for(task, 10)
    row = db.get_sweep_batch(batch)
    assert row["status"] == "completed" and row["failed_count"] == 0 and row["completed_count"] == 4
    assert platform.refusals > 0 and platform.max_active == 1


@pytest.mark.asyncio
async def test_capacity_refusals_give_up_after_the_preview_timeout(db):
    platform = CapacityPlatform(limit=0)
    manager = make_manager(db, platform)
    manager.preview_timeout = 0.05
    manager.CAPACITY_BACKOFF_SECONDS = 0.01
    with pytest.raises(PreviewFailed, match="kept refusing new backtests"):
        await manager._submit_preview(platform, "A = 1")
    assert platform.refusals >= 2


@pytest.mark.asyncio
async def test_other_submission_errors_fail_at_once(db):
    platform = CapacityPlatform(limit=0, refusal=lambda: ApiError(400, "line 3: bad", code="invalid_source"))
    manager = make_manager(db, platform)
    with pytest.raises(ApiError):
        await manager._submit_preview(platform, "A = 1")
    assert platform.refusals == 1
