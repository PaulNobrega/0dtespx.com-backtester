"""Sweep-wide concurrency: N platform backtests in flight across all strategies.

At concurrency N > 1 a sweep's strategies are searched at the same time and
share one cap of N platform slots (submit + poll + abandon). Concurrency 1 is
the strictly serial behaviour. The platform doubles speak the preview protocol
(:class:`sweep_fakes.ParamPlatform`); :class:`FlightPlatform` also counts the
backtests between submit and result, which is what the cap bounds.

The capacity part runs hours of platform time on a virtual clock
(:class:`VirtualTimeLoop`): with the account's limit below N, refused
submissions resubmit first and none fails while the sweep makes progress.

The HTTP client part checks that every retry is logged and counted, that a
throttled request does not hold an ``API_CONCURRENCY`` slot while it waits,
that concurrent 401s log in once, and that a request-rate 429 holds back
every request of the client.
"""

import asyncio
import json
import logging
import random
import re
import selectors
import time
from collections import Counter
from types import SimpleNamespace

import httpx
import pytest

from backend import main
from backend.database import Database
from backend.optimizers.manager import OptimizerManager, SweepSpec, _PlatformSlots
from packages.zerodtespx_api.dtespx_client import DteSpxClient
from packages.zerodtespx_api.dtespx_client.exceptions import AuthError, RateLimitError
from packages.zerodtespx_api.dtespx_client.mock import MockDteSpxClient
from sweep_fakes import (STRATEGY_PARAMS, ParamPlatform, fake_generate, make_batch, make_strategy, params_of,
                         platform_metrics)

MAX = [{"metric": "total_pnl", "direction": "maximize"}]
TWO = [{"metric": "total_pnl", "direction": "maximize"},
       {"metric": "max_drawdown_pct", "direction": "minimize"}]
TERMINAL = ("completed", "failed", "cancelled")
SPACE = {"SHORT_PUT_DELTA": {"values": [0.1, 0.2, 0.3, 0.4, 0.5]},
         "STOP_LOSS_PCT": {"values": [100, 150, 200, 250]}}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class FlightPlatform(ParamPlatform):
    """ParamPlatform that tracks backtests from submit until result or abandon."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.active: set[str] = set()
        self.max_active = 0
        self.samples: list[int] = []

    async def preview_strategy(self, source=None, **kwargs):
        response = await super().preview_strategy(source=source, **kwargs)
        self.active.add(response.source_hash)
        self.max_active = max(self.max_active, len(self.active))
        self.samples.append(len(self.active))
        return response

    async def preview_results(self, source_hash):
        result = await super().preview_results(source_hash)
        self.active.discard(source_hash)
        return result

    async def abandon_preview(self, source_hash):
        await super().abandon_preview(source_hash)
        self.active.discard(source_hash)

    def submitted_strategies(self) -> list[str]:
        return [strategy_of(s) for s in self.submitted]

    def submitted_hashes(self) -> list[str]:
        return sorted(self._sources)


class CapacityPlatform(FlightPlatform):
    """Accepts at most ``limit`` active backtests and refuses more, like the platform."""

    def __init__(self, limit=1, **kwargs):
        super().__init__(**kwargs)
        self.limit = limit
        self.refusals = 0

    async def preview_strategy(self, source=None, **kwargs):
        if len(self.active) >= self.limit:
            self.refusals += 1
            raise RateLimitError(429, "too many", code="too_many_active_backtests", retry_after=0.0)
        return await super().preview_strategy(source=source, **kwargs)


def strategy_of(source: str) -> str:
    match = re.search(r"^# Strategy ID: (.+)$", source, re.MULTILINE)
    assert match, "source was not produced by fake_generate"
    return match.group(1)


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "concurrency.db")
    database.initialize()
    yield database
    database.close()


def make_manager(db, platform):
    manager = OptimizerManager(api_client_factory=lambda: platform, db=db)
    manager._generate_code = fake_generate
    manager.CAPACITY_BACKOFF_SECONDS = 0.005
    return manager


def strategies(db, count, prefix="s", params=None):
    return [make_strategy(db, strategy_id=f"{prefix}{i}", params=params) for i in range(count)]


def grid_spec(uuids, values=(0.1,), concurrency=1, **kwargs):
    return SweepSpec(strategy_ids=list(uuids), sweep_mode=kwargs.pop("mode", "grid"),
                     objectives=kwargs.pop("objectives", MAX),
                     grid_params=kwargs.pop("grid_params", {"SHORT_PUT_DELTA": {"values": list(values)}}),
                     concurrency=concurrency, **kwargs)


async def until(predicate, timeout=10.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.005)


def batch_row(db, batch_id):
    return db.get_sweep_batch(batch_id)


def sweep_tasks(batch_id):
    prefix = f"sweep-{batch_id}-"
    return [t for t in asyncio.all_tasks() if t.get_name().startswith(prefix) and not t.done()]


async def run_sweep(manager, db, uuids, spec, timeout=30):
    batch = make_batch(db, uuids, concurrency=spec.concurrency)
    await asyncio.wait_for(manager.start_sweep(batch, spec), timeout)
    return batch


# ---------------------------------------------------------------------------
# The cap: N in flight across strategies, never more
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("concurrency", [2, 4, 10])
async def test_strategies_share_one_cap_of_n_backtests(db, concurrency):
    platform = FlightPlatform(delay=0.03)
    manager = make_manager(db, platform)
    uuids = strategies(db, 12)
    batch = await run_sweep(manager, db, uuids, grid_spec(uuids, concurrency=concurrency))
    row = batch_row(db, batch)
    assert row["status"] == "completed" and (row["completed_count"], row["failed_count"]) == (12, 0)
    assert platform.max_active == concurrency          # filled ...
    assert max(platform.samples) <= concurrency         # ... and never exceeded
    assert sorted(platform.submitted_strategies()) == sorted(f"s{i}" for i in range(12))
    # Free slots go to the earliest strategy: the first N submissions are the first N strategies.
    assert platform.submitted_strategies()[:concurrency] == [f"s{i}" for i in range(concurrency)]
    assert manager.platform_stats()["backtests_in_flight"] == 0
    assert not sweep_tasks(batch) and manager.active_sweeps == {}


@pytest.mark.asyncio
async def test_cap_holds_with_several_candidates_per_strategy(db):
    platform = FlightPlatform(delay=0.01)
    manager = make_manager(db, platform)
    uuids = strategies(db, 3)
    spec = grid_spec(uuids, values=(0.1, 0.15, 0.2, 0.25, 0.3, 0.35, 0.4), concurrency=4)
    batch = await run_sweep(manager, db, uuids, spec)
    row = batch_row(db, batch)
    assert row["status"] == "completed" and row["completed_count"] == 21
    assert platform.max_active == 4 and max(platform.samples) <= 4
    assert len(set(platform.submitted)) == platform.calls == 21  # nothing submitted twice


@pytest.mark.asyncio
async def test_a_single_strategy_sweep_still_runs_n_candidates_at_once(db):
    platform = FlightPlatform(delay=0.03)
    manager = make_manager(db, platform)
    (uuid,) = strategies(db, 1)
    spec = grid_spec([uuid], values=(0.1, 0.15, 0.2, 0.25, 0.3, 0.35, 0.4, 0.45), concurrency=4)
    batch = await run_sweep(manager, db, [uuid], spec)
    assert batch_row(db, batch)["status"] == "completed" and platform.calls == 8
    assert platform.max_active == 4


@pytest.mark.asyncio
async def test_concurrency_1_runs_strategies_strictly_in_order(db):
    platform = FlightPlatform(delay=0.005)
    manager = make_manager(db, platform)
    uuids = strategies(db, 3)
    values = (0.1, 0.2, 0.3)
    batch = await run_sweep(manager, db, uuids, grid_spec(uuids, values=values, concurrency=1))
    assert batch_row(db, batch)["status"] == "completed"
    assert platform.max_active == 1 and platform.max_inflight == 1
    # Today's order: strategy by strategy in plan order, each in grid order.
    expected = [(f"s{i}", v) for i in range(3) for v in values]
    assert [(strategy_of(s), params_of(s)["SHORT_PUT_DELTA"]) for s in platform.submitted] == expected


@pytest.mark.asyncio
async def test_concurrency_1_uses_no_slots_or_workers(db, monkeypatch):
    platform = FlightPlatform()
    manager = make_manager(db, platform)
    uuids = strategies(db, 2)
    seen = []
    original = OptimizerManager._run_strategy

    async def spy(self, run, entry, index):
        seen.append((run.slots, asyncio.current_task().get_name()))
        return await original(self, run, entry, index)

    monkeypatch.setattr(OptimizerManager, "_run_strategy", spy)
    batch = await run_sweep(manager, db, uuids, grid_spec(uuids, concurrency=1))
    # Both strategies ran in the sweep's own task, without a sweep-wide cap.
    assert seen == [(None, f"sweep-{batch}"), (None, f"sweep-{batch}")]


# ---------------------------------------------------------------------------
# Candidate identity: never submitted twice, even while in flight
# ---------------------------------------------------------------------------


def _clone_strategy(db, uuid, new_uuid):
    """A second strategies row with the same strategy_id (legacy data can hold one)."""
    row = dict(db.conn.execute("SELECT * FROM strategies WHERE id = ?", (uuid,)).fetchone())
    row["id"] = new_uuid
    columns = ", ".join(row)
    db.conn.execute(f"INSERT INTO strategies ({columns}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
    db.conn.commit()
    return new_uuid


@pytest.mark.asyncio
async def test_twin_rows_share_the_in_flight_backtest(db):
    gate = asyncio.Event()
    platform = FlightPlatform(gate=gate)
    manager = make_manager(db, platform)
    uuid = make_strategy(db, strategy_id="twin")
    twin = _clone_strategy(db, uuid, "twin-copy")
    batch = make_batch(db, [uuid, twin], concurrency=10)
    task = manager.start_sweep(batch, grid_spec([uuid, twin], values=(0.1, 0.2, 0.3), concurrency=10))
    await until(lambda: platform.calls == 3)
    await asyncio.sleep(0.1)
    assert platform.calls == 3                   # the twin waits for the three in flight
    gate.set()
    await asyncio.wait_for(task, 10)
    row = batch_row(db, batch)
    assert (row["status"], row["completed_count"], row["skipped_count"]) == ("completed", 3, 3)
    assert platform.calls == 3 and len(db.get_batch_member_runs(batch)) == 3


@pytest.mark.asyncio
async def test_a_failure_in_flight_is_shared_not_retried(db):
    gate = asyncio.Event()
    platform = FlightPlatform(gate=gate, fail_when=lambda p: p["SHORT_PUT_DELTA"] == 0.2)
    manager = make_manager(db, platform)
    uuid = make_strategy(db, strategy_id="twin")
    twin = _clone_strategy(db, uuid, "twin-copy")
    batch = make_batch(db, [uuid, twin], concurrency=4)
    task = manager.start_sweep(batch, grid_spec([uuid, twin], values=(0.1, 0.2), concurrency=4))
    await until(lambda: platform.calls == 2)
    gate.set()
    await asyncio.wait_for(task, 10)
    row = batch_row(db, batch)
    # The twin of the failure shares it without a retry and counts as failed
    # (a repeat of a failure is no cache hit, GG-3); the twin of the success is skipped.
    assert (row["completed_count"], row["failed_count"], row["skipped_count"]) == (1, 2, 1)
    assert platform.calls == 2


# ---------------------------------------------------------------------------
# Lifecycle with concurrent strategies
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cancel_abandons_every_in_flight_backtest_promptly(db):
    gate = asyncio.Event()
    platform = FlightPlatform(gate=gate)
    manager = make_manager(db, platform)
    uuids = strategies(db, 12)
    batch = make_batch(db, uuids, concurrency=10)
    task = manager.start_sweep(batch, grid_spec(uuids, concurrency=10))
    await until(lambda: len(platform.active) == 10)
    assert sweep_tasks(batch)

    started = time.monotonic()
    await manager.cancel_sweep(batch)
    assert time.monotonic() - started < 3
    assert task.done() and batch_row(db, batch)["status"] == "cancelled"
    assert sorted(platform.abandoned) == platform.submitted_hashes() and len(platform.abandoned) == 10
    assert platform.active == set() and platform.calls == 10
    assert db.get_batch_member_runs(batch) == []
    assert db.conn.execute("SELECT COUNT(*) FROM backtest_runs").fetchone()[0] == 0
    assert not sweep_tasks(batch) and not manager._run_lock.locked()
    assert manager.platform_stats()["backtests_in_flight"] == 0
    await until(lambda: not manager._abandon_tasks)


@pytest.mark.asyncio
async def test_cancel_while_a_twin_waits_for_the_shared_backtest(db):
    gate = asyncio.Event()
    platform = FlightPlatform(gate=gate)
    manager = make_manager(db, platform)
    uuid = make_strategy(db, strategy_id="twin")
    twin = _clone_strategy(db, uuid, "twin-copy")
    other = make_strategy(db, strategy_id="other")
    batch = make_batch(db, [uuid, twin, other], concurrency=4)
    task = manager.start_sweep(batch, grid_spec([uuid, twin, other], values=(0.1, 0.2), concurrency=4))
    await until(lambda: platform.calls == 4)     # twin's two + other's two; the copy waits on twin's
    await asyncio.sleep(0.05)
    assert platform.calls == 4 and len(platform.active) == 4
    await manager.cancel_sweep(batch)
    assert task.done() and batch_row(db, batch)["status"] == "cancelled"
    assert sorted(platform.abandoned) == platform.submitted_hashes() and platform.calls == 4
    assert db.conn.execute("SELECT COUNT(*) FROM backtest_runs").fetchone()[0] == 0
    assert not sweep_tasks(batch)


@pytest.mark.asyncio
async def test_pause_submits_nothing_new_even_for_candidates_waiting_for_a_slot(db):
    gate = asyncio.Event()
    platform = FlightPlatform(gate=gate)
    manager = make_manager(db, platform)
    uuids = strategies(db, 2)
    batch = make_batch(db, uuids, concurrency=2)
    events = []
    manager.add_listener(events.append)
    task = manager.start_sweep(batch, grid_spec(uuids, values=(0.1, 0.2, 0.3), concurrency=2))
    # Two of s0's candidates hold the slots; s1's first two wait for one.
    await until(lambda: platform.calls == 2)
    assert platform.submitted_strategies() == ["s0", "s0"]
    assert await manager.control_sweep(batch, "pause") == "paused"
    gate.set()                                       # the two in flight finish ...
    await until(lambda: batch_row(db, batch)["completed_count"] == 2)
    await asyncio.sleep(0.15)
    assert platform.calls == 2 and batch_row(db, batch)["status"] == "paused"  # ... nothing new starts
    assert await manager.control_sweep(batch, "resume") == "running"
    await asyncio.wait_for(task, 10)
    row = batch_row(db, batch)
    assert (row["status"], row["completed_count"], platform.calls) == ("completed", 6, 6)
    assert platform.max_active <= 2
    statuses = [e["status"] for e in events if e["type"] == "sweep_status"]
    assert statuses == ["running", "paused", "running", "completed"]
    progress = [e for e in events if e["type"] == "sweep_progress"]
    assert progress[-1]["completed"] == 6 and progress[-1]["total"] == 6


@pytest.mark.asyncio
async def test_a_second_process_cancelling_stops_every_strategy(db):
    gate = asyncio.Event()
    platform = FlightPlatform(gate=gate)
    owner = make_manager(db, platform)
    owner.HEARTBEAT_SECONDS = 0.02
    uuids = strategies(db, 5)
    batch = make_batch(db, uuids, concurrency=4)
    task = owner.start_sweep(batch, grid_spec(uuids, concurrency=4))
    await until(lambda: len(platform.active) == 4)
    other_db = Database(db.db_path)
    other_db.initialize()
    try:
        await OptimizerManager(db=other_db).cancel_sweep(batch)
        await asyncio.wait({task}, timeout=5)
        assert task.done() and sorted(platform.abandoned) == platform.submitted_hashes()
        assert "another server process" in batch_row(db, batch)["error_message"]
        assert not sweep_tasks(batch)
    finally:
        other_db.close()


@pytest.mark.asyncio
async def test_every_candidate_failing_across_strategies_fails_the_sweep(db):
    platform = FlightPlatform(delay=0.005, fail_when=lambda p: True)
    manager = make_manager(db, platform)
    uuids = strategies(db, 4)
    batch = await run_sweep(manager, db, uuids, grid_spec(uuids, values=(0.1, 0.2), concurrency=3))
    row = batch_row(db, batch)
    assert row["status"] == "failed" and "All 8 candidate(s) failed" in row["error_message"]
    assert (row["completed_count"], row["failed_count"]) == (0, 8)


@pytest.mark.asyncio
async def test_one_strategy_raising_stops_the_others_cleanly(db, monkeypatch, caplog):
    gate = asyncio.Event()
    platform = FlightPlatform(gate=gate)
    manager = make_manager(db, platform)
    uuids = strategies(db, 5)
    original = manager.candidate

    def candidate(entry, params, data_source):
        if entry.strategy_id == "s2":
            raise RuntimeError("boom")
        return original(entry, params, data_source)

    monkeypatch.setattr(manager, "candidate", candidate)
    batch = make_batch(db, uuids, concurrency=4)
    with caplog.at_level(logging.ERROR):
        task = manager.start_sweep(batch, grid_spec(uuids, concurrency=4))
        await asyncio.wait_for(task, 10)
    row = batch_row(db, batch)
    assert row["status"] == "failed"
    assert row["error_message"] == "Strategy 's2': RuntimeError: boom"
    # The searches that were in flight were cancelled and their backtests abandoned ...
    assert platform.calls >= 2 and sorted(platform.abandoned) == platform.submitted_hashes()
    assert platform.active == set()
    # ... and nothing is left running.
    assert not sweep_tasks(batch) and manager.active_sweeps == {} and not manager._run_lock.locked()
    assert manager.platform_stats()["backtests_in_flight"] == 0
    assert "Sweep %d failed" % batch in caplog.text and "strategy 's2' raised" in caplog.text
    await until(lambda: not manager._abandon_tasks)


# ---------------------------------------------------------------------------
# Capacity back-pressure with N in flight
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_capacity_refusals_with_n_in_flight_back_off_without_failing(db, caplog):
    platform = CapacityPlatform(limit=3, delay=0.02)
    manager = make_manager(db, platform)
    uuids = strategies(db, 8)
    with caplog.at_level(logging.WARNING, logger="backend.optimizers.manager"):
        batch = await run_sweep(manager, db, uuids, grid_spec(uuids, concurrency=8))
    row = batch_row(db, batch)
    assert row["status"] == "completed" and (row["completed_count"], row["failed_count"]) == (8, 0)
    assert platform.refusals > 0 and platform.max_active == 3
    assert manager.capacity_refusals == platform.refusals
    lines = [r.getMessage() for r in caplog.records if "Platform at capacity" in r.getMessage()]
    assert len(lines) == platform.refusals and all(r.levelno == logging.WARNING for r in caplog.records
                                                   if "Platform at capacity" in r.getMessage())
    assert lines[-1].count("since the server started") == 1
    assert f"{platform.refusals} since the server started" in lines[-1]
    assert manager.platform_stats() == {"backtests_in_flight": 0, "submissions_waiting": 0,
                                        "capacity_refusals": platform.refusals}


@pytest.mark.asyncio
async def test_capacity_back_off_is_jittered_and_never_below_retry_after(db, monkeypatch):
    from backend.optimizers import manager as manager_module

    class Refuser:
        def __init__(self, times, retry_after):
            self.times, self.retry_after = times, retry_after

        async def preview_strategy(self, source=None):
            if self.times:
                self.times -= 1
                raise RateLimitError(429, "busy", code="too_many_active_backtests", retry_after=self.retry_after)
            return "accepted"

    manager = OptimizerManager(db=db)
    waits = []

    async def fake_sleep(seconds, *args, **kwargs):
        waits.append(seconds)

    monkeypatch.setattr(manager_module.asyncio, "sleep", fake_sleep)
    assert await manager._submit_preview(Refuser(6, 0.0), "A = 1") == "accepted"
    bases = [5, 10, 20, 40, 60, 60]
    assert len(waits) == 6
    assert all(base <= wait <= base * 1.25 for base, wait in zip(bases, waits)), waits
    assert len({round(w / b, 6) for w, b in zip(waits, bases)}) > 1   # not in lockstep
    waits.clear()
    await manager._submit_preview(Refuser(3, 7.0), "A = 1")
    assert all(wait >= 7.0 for wait in waits)                           # Retry-After is a floor
    assert manager.capacity_refusals == 9


# ---------------------------------------------------------------------------
# Capacity refusals at N above the account's limit: fair, adaptive, bounded
# ---------------------------------------------------------------------------


class _VirtualSelector:
    """A selector that never blocks: when nothing is ready it advances the loop's clock."""

    def __init__(self, real):
        self.real = real
        self.loop = None

    def select(self, timeout=None):
        events = self.real.select(0)
        if not events:
            if timeout is None:
                raise RuntimeError("the virtual-time loop would block forever (deadlock)")
            self.loop.now += timeout
        return events

    def __getattr__(self, name):
        return getattr(self.real, name)


class VirtualTimeLoop(asyncio.SelectorEventLoop):
    """An event loop whose clock jumps to the next timer: hours of platform time in a second.

    Everything here (fake platform, manager, SQLite) is in-process, so no real
    I/O is waited for; the manager's own constants (10 s polls, 5-60 s
    back-off, 3600 s preview timeout) are used unchanged.
    """

    def __init__(self):
        selector = _VirtualSelector(selectors.SelectSelector())
        super().__init__(selector=selector)
        selector.loop = self
        self.now = 0.0

    def time(self):
        return self.now


def run_virtual(coroutine_factory):
    loop = VirtualTimeLoop()
    try:
        return loop.run_until_complete(coroutine_factory())
    finally:
        loop.close()


class TimedPlatform:
    """The platform's capacity rule in time: at most ``limit`` backtests run at once.

    Backtests take ``duration()`` platform seconds and free their capacity
    when they finish (the manager learns it on its next poll). Refusals are
    ``429 too_many_active_backtests``; ``client_retries`` models a client
    that retries a capacity refusal itself three times (>= 3 s apart), as the
    HTTP client did before it raised a refused submission at once (the real
    client: :class:`CapacityTransport`).
    """

    def __init__(self, limit, duration=lambda rng: rng.uniform(250, 650), client_retries=False, seed=1):
        self.limit = limit
        self.rng = random.Random(seed)
        self.duration = duration
        self.client_retries = client_retries
        self.finish: dict[str, float] = {}
        self.sources: dict[str, str] = {}
        self.posts: list[float] = []         # time of every POST attempt
        self.accepted: list[float] = []      # time of every accepted POST
        self.refusals = 0
        self.max_active = 0
        self.first_try: dict[str, float] = {}
        self.accept_waits: list[float] = []
        self.abandoned: list[str] = []
        self.busy = 0.0                      # summed backtest durations

    def now(self):
        return asyncio.get_running_loop().time()

    def active(self):
        now = self.now()
        return sum(1 for t in self.finish.values() if t > now)

    async def _attempt(self, source):
        await asyncio.sleep(0.3)                          # request latency
        now = self.now()
        self.posts.append(now)
        self.first_try.setdefault(source, now)
        if self.active() >= self.limit:
            self.refusals += 1
            raise RateLimitError(429, "too many active backtests", code="too_many_active_backtests")
        source_hash = f"h{len(self.finish) + 1}"
        duration = self.duration(self.rng)
        self.busy += duration
        self.finish[source_hash] = now + duration
        self.sources[source_hash] = source
        self.accepted.append(now)
        self.max_active = max(self.max_active, self.active())
        self.accept_waits.append(now - self.first_try[source])
        return SimpleNamespace(source_hash=source_hash)

    async def preview_strategy(self, source=None, **_kwargs):
        if not self.client_retries:
            return await self._attempt(source)
        for attempt in range(4):
            try:
                return await self._attempt(source)
            except RateLimitError:
                if attempt == 3:
                    raise
                await asyncio.sleep(max(2 ** attempt + self.rng.random(), 3.0))

    async def preview_results(self, source_hash):
        await asyncio.sleep(0.2)
        if self.now() < self.finish[source_hash]:
            return SimpleNamespace(status="processing", covered_days=0, total_sessions=100, metrics=None,
                                   trades=None, exec_status="queued", source_hash=source_hash)
        params = params_of(self.sources[source_hash])
        return SimpleNamespace(status="completed", metrics=platform_metrics(params), trades=[], daily_pnls=[],
                               source_hash=source_hash, raw={"fake": True})

    async def abandon_preview(self, source_hash):
        self.abandoned.append(source_hash)
        self.finish[source_hash] = 0.0

    async def close(self):
        return None


def _timed_sweep(tmp_path, platform, strategies_count, concurrency, values=(0.1,), preview_timeout=3600.0):
    """Run one grid sweep on the virtual clock; returns (row, failed error texts, elapsed platform seconds)."""

    async def scenario():
        database = Database(tmp_path / "timed.db")
        database.initialize()
        try:
            manager = OptimizerManager(api_client_factory=lambda: platform, db=database,
                                       preview_timeout=preview_timeout)
            manager._generate_code = fake_generate
            uuids = strategies(database, strategies_count)
            batch = make_batch(database, uuids, concurrency=concurrency)
            loop = asyncio.get_running_loop()
            started = loop.time()
            await manager.start_sweep(batch, grid_spec(uuids, values=values, concurrency=concurrency))
            errors = [r[0] for r in database.conn.execute(
                "SELECT error_message FROM backtest_runs WHERE status = 'failed'")]
            return database.get_sweep_batch(batch), errors, loop.time() - started, manager
        finally:
            database.close()

    return run_virtual(scenario)


@pytest.mark.parametrize("client_retries", [False, True])
def test_73_strategies_at_concurrency_10_on_an_account_limit_of_3_all_complete(tmp_path, client_retries):
    # The live case: 73 one-candidate strategies, 250-650 s backtests, account limit 3.
    platform = TimedPlatform(limit=3, client_retries=client_retries)
    row, errors, elapsed, manager = _timed_sweep(tmp_path, platform, 73, concurrency=10)
    assert errors == [] and (row["status"], row["completed_count"], row["failed_count"]) == ("completed", 73, 0)
    assert platform.max_active == 3
    # Refusals are bounded: the first burst (7) plus the probes for more capacity,
    # after 3, 6, 12, 24, 24 ... acceptances in a row (12 in all with this seed;
    # 30 when every probe came 3 acceptances after the last, about 1100 before
    # that), each 4 POSTs when the client retries quietly.
    assert platform.refusals <= (60 if client_retries else 20), platform.refusals
    # The platform is kept busy: close to the ideal of all backtest time spread over 3 slots.
    assert elapsed <= platform.busy / 3 * 1.1, (elapsed, platform.busy / 3)
    assert manager.platform_stats()["backtests_in_flight"] == 0


@pytest.mark.parametrize("limit, count", [(1, 20), (2, 40), (6, 73)])
def test_other_account_limits_complete_without_failures(tmp_path, limit, count):
    platform = TimedPlatform(limit=limit, client_retries=True, seed=limit)
    row, errors, elapsed, _manager = _timed_sweep(tmp_path, platform, count, concurrency=10)
    assert errors == [] and row["completed_count"] == count and row["failed_count"] == 0
    assert platform.max_active == limit
    assert elapsed <= platform.busy / limit * 1.15


class CapacityTransport:
    """The account limit behind the real HTTP client (``httpx.MockTransport`` handler).

    At most ``limit`` backtests run at once; a POST beyond that is answered
    ``429 too_many_active_backtests`` with ``Retry-After: retry_after``. Backtests take
    250-650 s; results are platform-shaped snapshots. Every POST is recorded
    with the time it was sent (``sends``) and the time it was answered.
    """

    DAY = {"date": "2024-01-02", "net_pnl": "100", "gross_pnl": "103", "num_filled": 2,
           "num_orders": 2, "nlv": "100100"}

    def __init__(self, limit, retry_after=5.0, seed=5):
        self.limit = limit
        self.retry_after = retry_after
        self.rng = random.Random(seed)
        self.finish: dict[str, float] = {}
        self.sources: dict[str, str] = {}
        self.sends: list[tuple[float, str]] = []      # (sent at, source) of every POST
        self.refused: list[tuple[float, str]] = []    # (answered at, source)
        self.accepted: list[tuple[float, str]] = []   # (answered at, source)
        self.max_active = 0
        self.busy = 0.0

    def now(self):
        return asyncio.get_running_loop().time()

    def active(self):
        now = self.now()
        return sum(1 for t in self.finish.values() if t > now)

    async def handler(self, request):
        path = request.url.path
        if request.method == "POST" and path == "/strategies/preview":
            source = json.loads(request.content)["source"]
            self.sends.append((self.now(), source))
            await asyncio.sleep(0.3)                                  # request latency
            now = self.now()
            if self.active() >= self.limit:
                self.refused.append((now, source))
                return httpx.Response(429, headers={"Retry-After": f"{self.retry_after:g}"},
                                      json={"error": "too_many_active_backtests",
                                            "message": f"{self.limit} backtests already running"})
            source_hash = f"h{len(self.finish) + 1}"
            duration = self.rng.uniform(250, 650)
            self.busy += duration
            self.finish[source_hash] = now + duration
            self.sources[source_hash] = source
            self.accepted.append((now, source))
            self.max_active = max(self.max_active, self.active())
            return httpx.Response(200, json={"source_hash": source_hash, "status": "processing"})
        await asyncio.sleep(0.2)
        match = re.fullmatch(r"/strategies/preview/(h\d+)/results", path)
        if request.method == "GET" and match:
            source_hash = match.group(1)
            if self.now() < self.finish[source_hash]:
                return httpx.Response(200, json={"snapshot": {"source_hash": source_hash, "exec_status": "queued",
                                                              "covered_days": 0, "total_sessions": 1}})
            return httpx.Response(200, json={"snapshot": {
                "source_hash": source_hash, "exec_status": "idle", "covered_days": 1, "total_sessions": 1,
                "results": {"metrics": {"ending_nlv": "100100"}, "days": [self.DAY]}}})
        if request.method == "POST" and path == "/strategies/preview/abandon":
            self.finish[json.loads(request.content)["source_hash"]] = 0.0
            return httpx.Response(200, json={})
        return httpx.Response(404, json={"error": "not_found"})


def test_the_real_client_hands_every_refusal_to_the_sweep_which_resubmits_oldest_first(tmp_path):
    # The client used to retry a capacity 429 itself (3 times, Retry-After apart)
    # while its candidate kept its sweep slot: the sweep did not hear of the
    # refusal for up to 3 x 120 s, and a slot freed meanwhile went to a new
    # candidate first (with this seed: 39 refused POSTs, 9 of them reported,
    # 5 overtakes).
    platform = CapacityTransport(limit=3, retry_after=120.0)
    client = DteSpxClient(token=TOKEN, base_url="https://api.example.invalid", max_retries=3)
    client._http = httpx.AsyncClient(transport=httpx.MockTransport(platform.handler),
                                     base_url="https://api.example.invalid")
    row, errors, elapsed, manager = _timed_sweep(tmp_path, client, 30, concurrency=10)
    assert errors == [] and (row["status"], row["completed_count"], row["failed_count"]) == ("completed", 30, 0)
    assert platform.max_active == 3 and len(platform.accepted) == 30 and platform.refused
    # One POST per refusal, and the sweep heard of every one of them.
    assert len(platform.sends) == len(platform.accepted) + len(platform.refused)
    assert manager.capacity_refusals == len(platform.refused)
    assert client.retry_stats["by_kind"]["rate_limited"] == 0 and client.retry_stats["exhausted"] == 0
    # Oldest first: no candidate sent after the sweep learned of a refusal is
    # accepted before the refused candidate.
    accepted_at = {source: at for at, source in platform.accepted}
    first_refusal: dict[str, float] = {}
    for at, source in platform.refused:
        first_refusal.setdefault(source, at)
    first_send: dict[str, float] = {}
    for at, source in platform.sends:
        first_send.setdefault(source, at)
    for refused_source, refused_at in first_refusal.items():
        overtaken_by = [s for s, sent in first_send.items()
                        if sent > refused_at + 1e-6 and accepted_at[s] < accepted_at[refused_source]]
        assert overtaken_by == [], (strategy_of(refused_source), [strategy_of(s) for s in overtaken_by])
    assert elapsed <= platform.busy / 3 * 1.15, (elapsed, platform.busy / 3)


def test_a_refused_candidate_does_not_fail_while_the_sweep_keeps_finishing_backtests(tmp_path):
    # Account limit 1: the last strategies wait far longer than the preview timeout
    # (3600 s) for their turn, but backtests of the sweep finish all along.
    platform = TimedPlatform(limit=1)
    row, errors, _elapsed, _manager = _timed_sweep(tmp_path, platform, 14, concurrency=10)
    assert errors == [] and row["completed_count"] == 14
    assert max(platform.accept_waits) > 3600


def test_refusals_without_any_progress_fail_after_the_preview_timeout(tmp_path):
    platform = TimedPlatform(limit=0)
    row, errors, elapsed, _manager = _timed_sweep(tmp_path, platform, 3, concurrency=3)
    assert row["status"] == "failed" and row["failed_count"] == 3
    assert all("kept refusing new backtests (at capacity) for 3600s without accepting or finishing" in e
               for e in errors), errors
    assert 3600 <= elapsed <= 3600 + 200
    # One probe at a time on the back-off timer (5 s doubling to 60 s), not a stream from every candidate.
    assert platform.refusals <= 3600 / 60 + 10, platform.refusals


def test_a_single_strategy_grid_above_the_limit_completes(tmp_path):
    platform = TimedPlatform(limit=3, client_retries=True)
    values = tuple(round(0.1 + 0.01 * i, 2) for i in range(30))
    row, errors, _elapsed, _manager = _timed_sweep(tmp_path, platform, 1, concurrency=10, values=values)
    assert errors == [] and row["completed_count"] == 30 and platform.max_active == 3
    assert platform.refusals <= 100, platform.refusals


def test_pause_with_a_capacity_refusing_platform_submits_nothing(tmp_path):
    platform = TimedPlatform(limit=2, duration=lambda rng: 300.0)

    async def scenario():
        database = Database(tmp_path / "pause.db")
        database.initialize()
        try:
            manager = OptimizerManager(api_client_factory=lambda: platform, db=database)
            manager._generate_code = fake_generate
            uuids = strategies(database, 12)
            batch = make_batch(database, uuids, concurrency=6)
            task = manager.start_sweep(batch, grid_spec(uuids, concurrency=6))
            await asyncio.sleep(30)            # 2 accepted, 4 refused and waiting to resubmit
            assert len(platform.accepted) == 2 and platform.refusals >= 4
            assert manager.platform_stats()["submissions_waiting"] >= 1
            assert await manager.control_sweep(batch, "pause") == "paused"
            await asyncio.sleep(1)             # let a POST already on the wire land
            posts_at_pause = len(platform.posts)
            await asyncio.sleep(2000)          # backtests finish meanwhile; refusal timers expire
            assert len(platform.posts) == posts_at_pause            # nothing submitted while paused
            assert database.get_sweep_batch(batch)["completed_count"] == 2
            assert await manager.control_sweep(batch, "resume") == "running"
            await asyncio.wait_for(task, 20000)
            row = database.get_sweep_batch(batch)
            assert (row["status"], row["completed_count"], row["failed_count"]) == ("completed", 12, 0)
        finally:
            database.close()

    run_virtual(scenario)


def test_cancel_while_refused_submissions_wait_submits_nothing_more(tmp_path):
    platform = TimedPlatform(limit=2, duration=lambda rng: 300.0)

    async def scenario():
        database = Database(tmp_path / "cancel.db")
        database.initialize()
        try:
            manager = OptimizerManager(api_client_factory=lambda: platform, db=database)
            manager._generate_code = fake_generate
            uuids = strategies(database, 8)
            batch = make_batch(database, uuids, concurrency=6)
            task = manager.start_sweep(batch, grid_spec(uuids, concurrency=6))
            await asyncio.sleep(30)
            assert manager.platform_stats()["submissions_waiting"] >= 1
            await manager.cancel_sweep(batch)
            posts = len(platform.posts)
            await asyncio.sleep(1000)
            assert task.done() and len(platform.posts) == posts
            assert sorted(platform.abandoned) == sorted(platform.finish)   # the 2 accepted ones
            assert manager.platform_stats() == {"backtests_in_flight": 0, "submissions_waiting": 0,
                                                "capacity_refusals": platform.refusals}
        finally:
            database.close()

    run_virtual(scenario)


@pytest.mark.asyncio
async def test_a_refusal_holds_new_candidates_and_the_oldest_refusal_resubmits_first():
    slots = _PlatformSlots(4)
    a, b, c, d = [await slots.acquire(i) for i in range(4)]
    a.accept()
    b.accept()                                   # the platform runs 2 ...
    refused_c = asyncio.ensure_future(c.refused(60.0))
    await asyncio.sleep(0)
    refused_d = asyncio.ensure_future(d.refused(60.0))
    await asyncio.sleep(0)
    assert slots.allowed == 2 and slots.in_use == 2 and slots.retrying == 2   # ... and refused 2 more
    fresh = asyncio.ensure_future(slots.acquire(0))
    await asyncio.sleep(0)
    assert not fresh.done()                      # a new candidate waits behind the refusals
    slots.release(a)                             # a backtest finished: capacity for the oldest refusal
    await asyncio.sleep(0)
    assert refused_c.done() and not refused_d.done() and not fresh.done()
    c.accept()
    slots.release(b)
    await asyncio.sleep(0)
    assert refused_d.done() and not fresh.done()
    d.accept()
    slots.release(c)
    await asyncio.sleep(0)
    assert fresh.done() and slots.refusals == 2
    slots.release(d)
    slots.release(fresh.result())
    assert slots.in_use == 0 and slots.accepted == 0


@pytest.mark.asyncio
async def test_after_a_run_of_acceptances_the_cap_creeps_back_up():
    slots = _PlatformSlots(4)
    first, second = await slots.acquire(), await slots.acquire()
    first.accept()
    waiting = asyncio.ensure_future(second.refused(0.0))
    await asyncio.sleep(0.01)
    # Its timer expired, but the platform already runs the one backtest allowed.
    assert slots.allowed == 1 and not waiting.done()
    slots.release(first)                         # finished: the refused one resubmits
    await asyncio.wait_for(waiting, 1)
    second.accept()                              # 1 accepted in a row at allowed 1: allowed 2
    assert slots.allowed == 2
    third = await asyncio.wait_for(slots.acquire(), 1)
    third.accept()
    assert slots.allowed == 2                    # 1 of the 2 needed
    slots.release(second)
    fourth = await asyncio.wait_for(slots.acquire(), 1)
    fourth.accept()                              # 2 in a row: allowed 3
    assert slots.allowed == 3
    for ticket in (third, fourth):
        slots.release(ticket)


@pytest.mark.asyncio
async def test_refused_probes_wait_longer_and_an_accepted_probe_resets_the_pace():
    # The account runs 2 at once, the sweep may run 4. Each turn: the oldest
    # backtest finishes and its slot goes to the next submission (a refused
    # one first); a free slot above the account's limit is a probe.
    slots = _PlatformSlots(4)
    running, retrying = [], []

    async def submit(limit):
        await asyncio.sleep(0)
        ticket = next((t for t, waiting in retrying if waiting.done()), None)
        if ticket is not None:
            retrying[:] = [(t, w) for t, w in retrying if t is not ticket]
        else:
            ticket = await asyncio.wait_for(slots.acquire(), 1)
        if len(running) < limit:
            ticket.accept()
            running.append(ticket)
            return True
        retrying.append((ticket, asyncio.ensure_future(ticket.refused(60.0))))
        await asyncio.sleep(0)
        return False

    async def turn(limit):
        slots.release(running.pop(0))
        assert await submit(limit)

    assert await submit(2) and await submit(2) and not await submit(2)
    assert slots.allowed == 2
    runs = []                    # acceptances in a row before each refused probe
    while len(runs) < 5:
        count = 0
        while slots.in_use == slots.allowed:
            await turn(2)
            count += 1
        assert not await submit(2)                # the probe, refused: the account still runs 2
        assert slots.allowed == 2
        runs.append(count)
    assert runs == [2, 4, 8, 16, 16]              # doubling, at most PROBE_BACKOFF_MAX x allowed
    assert slots.refusals == 1 + 5

    # The account now runs 3: the next probe is accepted, and probing is back to its normal pace.
    count = 0
    while slots.in_use == slots.allowed:
        await turn(3)
        count += 1
    assert count == 16 and await submit(3)        # the probe accepted: 3 of the sweep's running
    count = 1
    while slots.in_use == slots.allowed:
        await turn(3)
        count += 1
    assert count == 3 and slots.allowed == 4      # allowed (3) acceptances in a row, not 3 x 8
    assert slots.refusals == 6 and slots.peak_accepted == 3
    while running:
        slots.release(running.pop())
    assert slots.in_use == 0 and slots.accepted == 0 and slots.waiting == 0


@pytest.mark.asyncio
async def test_a_refusal_before_any_acceptance_is_corrected_by_the_acceptances():
    slots = _PlatformSlots(4)
    a, b, c = [await slots.acquire() for _ in range(3)]
    waiting = asyncio.ensure_future(c.refused(60.0))   # refused before a and b were answered
    await asyncio.sleep(0)
    assert slots.allowed == 1
    a.accept()
    b.accept()                                   # the platform runs 2 after all
    assert slots.allowed == 2 and not waiting.done()
    waiting.cancel()
    await asyncio.sleep(0)
    slots.release(c)
    for ticket in (a, b):
        slots.release(ticket)
    assert slots.in_use == 0 and slots.accepted == 0 and slots.waiting == 0


@pytest.mark.asyncio
async def test_capacity_back_off_never_waits_less_than_a_long_retry_after(db, monkeypatch):
    from backend.optimizers import manager as manager_module

    class Refuser:
        def __init__(self):
            self.times = 2

        async def preview_strategy(self, source=None):
            if self.times:
                self.times -= 1
                raise RateLimitError(429, "busy", code="too_many_active_backtests", retry_after=120.0)
            return "accepted"

    manager = OptimizerManager(db=db)
    waits = []

    async def fake_sleep(seconds, *args, **kwargs):
        waits.append(seconds)

    monkeypatch.setattr(manager_module.asyncio, "sleep", fake_sleep)
    assert await manager._submit_preview(Refuser(), "A = 1") == "accepted"
    assert len(waits) == 2 and all(120.0 <= w <= 150.0 for w in waits), waits


def test_capacity_log_lines_are_truncated(tmp_path, caplog):
    long = "x" * 5000

    class Platform(TimedPlatform):
        async def _attempt(self, source):
            try:
                return await super()._attempt(source)
            except RateLimitError:
                raise RateLimitError(429, long, code="too_many_active_backtests") from None

    platform = Platform(limit=1, duration=lambda rng: 100.0)
    with caplog.at_level(logging.WARNING, logger="backend.optimizers.manager"):
        row, errors, _elapsed, _manager = _timed_sweep(tmp_path, platform, 3, concurrency=3)
    assert errors == [] and row["completed_count"] == 3
    lines = [r.getMessage() for r in caplog.records if "Platform at capacity" in r.getMessage()]
    assert lines and all(len(line) < 600 for line in lines)


# ---------------------------------------------------------------------------
# Plan parity at concurrency 10 (grid counts are exact)
# ---------------------------------------------------------------------------


@pytest.fixture
def live(api, monkeypatch):
    platform = FlightPlatform(delay=0.01)
    monkeypatch.setattr(main.app.state, "api_client", platform)
    monkeypatch.setattr(main.app.state, "logged_in", True)
    monkeypatch.setattr(main.optimizer_manager, "_generate_code", fake_generate)
    api.platform = platform
    return api


def _body(uuids, **overrides):
    request = {
        "name": "t", "strategy_ids": list(uuids), "sweep_mode": "grid",
        "objective_metric": "total_pnl", "objective_direction": "maximize",
        "grid_params": {"SHORT_PUT_DELTA": {"values": [0.1, 0.2, 0.3]}},
        "concurrency": 1, "budget_pct": 100,
    }
    request.update(overrides)
    return request


def _launch(api, request, timeout=30.0):
    response = api.post("/api/sweeps", json=request)
    assert response.status_code == 200, response.text
    batch_id = response.json()["batch_id"]
    deadline = time.monotonic() + timeout
    while True:
        batch = api.get(f"/api/sweeps/{batch_id}").json()
        if batch["status"] in TERMINAL:
            return batch
        assert time.monotonic() < deadline, f"sweep {batch_id} still {batch['status']}"
        time.sleep(0.02)


def test_grid_plan_counts_equal_the_launch_at_concurrency_10(live):
    db = live.db
    a = make_strategy(db, strategy_id="pa")
    twin = _clone_strategy(db, a, "pa-copy")
    b = make_strategy(db, strategy_id="pb", params={**STRATEGY_PARAMS, "SHORT_DELTA_STOP": 0.5})
    c = make_strategy(db, strategy_id="pc")
    others = [make_strategy(db, strategy_id=f"px{i}") for i in range(8)]
    grid = {"SHORT_PUT_DELTA": {"values": [0.1, 0.2, 0.3]}, "SHORT_DELTA_STOP": {"values": [0.05, 0.5, 0.6]}}
    # Fill part of the cache first: two of pc's candidates.
    first = _launch(live, _body([c], grid_params={"SHORT_PUT_DELTA": {"values": [0.1, 0.2]}}))
    assert first["status"] == "completed"
    calls_before = live.platform.calls

    request = _body([a, twin, b, c, *others], grid_params=grid, concurrency=10)
    response = live.post("/api/sweeps/plan", json=request)
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview["exact"] is True
    rows = preview["strategies"]
    duplicates = sum(r["duplicates"] for r in rows)
    invalid = sum(r["invalid"] for r in rows)
    assert duplicates == 3 and invalid > 0 and preview["cached_total"] == 2

    batch = _launch(live, request)
    assert batch["status"] == "completed"
    assert batch["completed_count"] == preview["new_total"]
    assert batch["skipped_count"] == preview["cached_total"] + duplicates
    assert batch["failed_count"] == invalid
    assert live.platform.calls - calls_before == preview["new_total"]
    assert len(set(live.platform.submitted)) == live.platform.calls
    assert 1 < live.platform.max_active <= 10


# ---------------------------------------------------------------------------
# Adaptive modes with several strategies at concurrency > 1
# ---------------------------------------------------------------------------


ADAPTIVE = [
    ("optuna", MAX, {"optuna_params": {"n_trials": 6, "seed": 11}}),
    ("pareto", TWO, {"optuna_params": {"n_trials": 8, "population_size": 4, "seed": 12}}),
    ("genetic", MAX, {"genetic_params": {"n_trials": 6, "population_size": 3, "generations": 2, "seed": 13}}),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode, objectives, settings", ADAPTIVE, ids=[m for m, _o, _s in ADAPTIVE])
async def test_adaptive_multi_strategy_sweeps_stay_within_their_bounds(db, mode, objectives, settings):
    platform = FlightPlatform(delay=0.005)
    manager = make_manager(db, platform)
    uuids = strategies(db, 3)
    spec = grid_spec(uuids, concurrency=4, mode=mode, objectives=objectives, grid_params=SPACE, **settings)
    plan = manager.plan_sweep(spec.resolved())
    batch = await run_sweep(manager, db, uuids, spec)
    row = batch_row(db, batch)
    assert row["status"] == "completed" and row["failed_count"] == 0
    assert platform.max_active <= 4 and max(platform.samples) <= 4
    per_strategy = Counter(platform.submitted_strategies())
    for index, entry in enumerate(plan.strategies):
        fewest, most = manager._optimizer_for(plan.spec, index).trial_bounds(entry.space, entry.budget)
        assert fewest <= per_strategy[entry.strategy_id] <= most, (entry.strategy_id, per_strategy)
    assert len(set(platform.submitted)) == platform.calls == row["completed_count"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode, objectives, settings", ADAPTIVE, ids=[m for m, _o, _s in ADAPTIVE])
async def test_each_strategy_keeps_its_own_seeded_search(db, mode, objectives, settings):
    """Interleaving with other strategies does not change what a strategy evaluates:
    each strategy's candidates equal those of its optimizer run alone with the same
    seed stream, concurrency and (stored) objective values."""
    import json

    from backend.optimizers import pareto

    platform = FlightPlatform(delay=0.002)
    manager = make_manager(db, platform)
    uuids = strategies(db, 3)
    spec = grid_spec(uuids, concurrency=3, mode=mode, objectives=objectives, grid_params=SPACE, **settings)
    plan = manager.plan_sweep(spec.resolved())
    batch = await run_sweep(manager, db, uuids, spec)
    swept = list(SPACE)
    stored: dict[tuple, list] = {}
    seen: dict[str, list] = {}
    for row in db.get_batch_member_runs(batch):
        params = json.loads(row["params_json"])
        key = (row["strategy_id"], tuple(params[n] for n in swept))
        stored[key] = pareto.objective_values(row, plan.spec.objectives)
        seen.setdefault(row["strategy_id"], []).append(key[1])

    for index, entry in enumerate(plan.strategies):
        optimizer = manager._optimizer_for(plan.spec, index)   # the same seed stream as the sweep's

        async def evaluate(params, meta, sid=entry.strategy_id):
            return stored.get((sid, tuple(params[n] for n in swept)))

        await optimizer.optimize(entry.space, plan.spec.objectives, entry.budget, evaluate, concurrency=3)
        alone = [tuple(r["params"][n] for n in swept) for r in optimizer.results]
        assert sorted(seen[entry.strategy_id]) == sorted(alone), entry.strategy_id


# ---------------------------------------------------------------------------
# _PlatformSlots
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_slots_serve_the_earliest_strategy_first_and_survive_cancelled_waiters():
    slots = _PlatformSlots(1)
    held = await slots.acquire(0)
    order = []
    tickets = {}

    async def want(priority, name):
        tickets[name] = await slots.acquire(priority)
        order.append(name)

    late = asyncio.ensure_future(want(5, "late"))
    early = asyncio.ensure_future(want(1, "early"))
    gone = asyncio.ensure_future(want(0, "gone"))
    await asyncio.sleep(0)
    gone.cancel()                                # a cancelled waiter leaves the queue
    await asyncio.sleep(0)
    assert slots.waiting == 2
    slots.release(held)
    await asyncio.sleep(0)
    assert order == ["early"] and slots.in_use == 1
    slots.release(tickets["early"])
    await asyncio.sleep(0)
    assert order == ["early", "late"]
    slots.release(tickets["late"])
    assert slots.in_use == 0 and slots.peak == 1 and late.done() and early.done()


@pytest.mark.asyncio
async def test_a_slot_granted_to_a_cancelled_waiter_is_passed_on():
    slots = _PlatformSlots(1)
    held = await slots.acquire()
    first = asyncio.ensure_future(slots.acquire())
    second = asyncio.ensure_future(slots.acquire())
    await asyncio.sleep(0)
    slots.release(held)      # grants first ...
    first.cancel()           # ... which is cancelled before it resumes
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert first.cancelled() and second.done() and slots.in_use == 1


# ---------------------------------------------------------------------------
# HTTP client: retries are logged, counted and do not hold a slot
# ---------------------------------------------------------------------------


TOKEN = "SECRET-TOKEN-abc123"


def client_for(handler, **kwargs):
    client = DteSpxClient(token=TOKEN, base_url="https://api.example.invalid", **kwargs)
    client._http = httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                     base_url="https://api.example.invalid")
    return client


@pytest.fixture
def no_sleep(monkeypatch):
    slept = []

    async def fake_sleep(seconds, *args, **kwargs):
        slept.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    return slept


def _retry_lines(caplog):
    return [r for r in caplog.records if r.name.endswith("dtespx_client.client")]


@pytest.mark.asyncio
async def test_every_retry_kind_is_logged_at_warning_and_counted(no_sleep, caplog):
    answers = [
        lambda r: httpx.Response(429, headers={"Retry-After": "2"}, json={"error": "rate_limited"}),
        lambda r: httpx.Response(503, json={"code": "maintenance"}),
        lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("slow", request=r)),
        lambda r: (_ for _ in ()).throw(httpx.ConnectError("refused", request=r)),
        lambda r: httpx.Response(200, json={"source_hash": "abc", "status": "processing"}),
    ]
    requests = []

    def handler(request):
        requests.append(request)
        return answers[len(requests) - 1](request)

    client = client_for(handler, max_retries=4)
    with caplog.at_level(logging.WARNING):
        response = await client.preview_strategy(source="A = 1")
    assert response.source_hash == "abc" and len(requests) == 5
    stats = client.retry_stats
    assert stats["by_kind"] == {"rate_limited": 1, "server_error": 1, "timeout": 1, "connection_error": 1,
                                "relogin": 0}
    assert stats["total"] == 4 and stats["exhausted"] == 0 and stats["concurrency"] == 8
    assert stats["last"]["kind"] == "connection_error" and stats["last"]["path"] == "/strategies/preview"
    lines = _retry_lines(caplog)
    assert len(lines) == 4 and all(r.levelno == logging.WARNING for r in lines)
    texts = [r.getMessage() for r in lines]
    assert "POST /strategies/preview -> HTTP 429 rate_limited" in texts[0]
    assert "retrying in 2.0s" in texts[0] and "rate_limited retries so far: 1" in texts[0]
    assert "HTTP 503 maintenance" in texts[1] and "ReadTimeout" in texts[2] and "ConnectError" in texts[3]
    assert "all kinds: 4" in texts[3]
    # The 429's Retry-After is a client-wide hold-off (with the frozen clock of
    # no_sleep, every later attempt sees it again); then the three back-offs.
    assert no_sleep[0] == pytest.approx(2.0, abs=0.05) and len(no_sleep) >= 4
    assert TOKEN not in caplog.text and "A = 1" not in caplog.text
    await client.close()


@pytest.mark.asyncio
async def test_relogin_and_exhausted_retries_are_logged(no_sleep, caplog, monkeypatch):
    statuses = iter([401, 200])
    client = client_for(lambda r: httpx.Response(next(statuses), json={"email": "x@example.invalid"}),
                        max_retries=2)

    async def restore():
        return True

    monkeypatch.setattr(client, "restore_session", restore)
    with caplog.at_level(logging.WARNING):
        await client.get_user()
        assert client.retry_stats["by_kind"]["relogin"] == 1
        assert "logged in again, retrying" in caplog.text and "-> HTTP 401" in caplog.text

        always = client_for(lambda r: httpx.Response(429, text="slow down"), max_retries=1)
        with pytest.raises(RateLimitError):
            await always._request("GET", "/user?api_key=hush")
    assert always.retry_stats["exhausted"] == 1 and always.retry_stats["by_kind"]["rate_limited"] == 1
    assert "GET /user still failing after 1 retry (HTTP 429); giving up" in caplog.text
    assert "hush" not in caplog.text and "api_key" not in caplog.text and TOKEN not in caplog.text
    await client.close()
    await always.close()


@pytest.mark.asyncio
async def test_an_object_shaped_error_code_is_logged_not_crashed_on(no_sleep, caplog):
    from packages.zerodtespx_api.dtespx_client.exceptions import ApiError

    body = {"error": {"code": "maintenance", "message": "back soon"}}
    client = client_for(lambda r: httpx.Response(503, json=body), max_retries=1)
    with caplog.at_level(logging.WARNING), pytest.raises(ApiError) as info:
        await client._request("GET", "/user")
    assert info.value.status == 503 and info.value.code == "maintenance"
    assert client.retry_stats["by_kind"]["server_error"] == 1 and client.retry_stats["exhausted"] == 1
    assert "giving up" in caplog.text and "maintenance" in caplog.text
    await client.close()


def test_object_shaped_capacity_refusals_are_recognised():
    from packages.zerodtespx_api.dtespx_client.client import is_capacity_error
    from packages.zerodtespx_api.dtespx_client.exceptions import ApiError

    assert is_capacity_error(ApiError(409, "busy", body={"error": {"code": "too_many_active_backtests"}}))
    assert not is_capacity_error(ApiError(400, "bad", body={"error": {"code": "invalid_source"}, "code": ["x"]}))


@pytest.mark.asyncio
@pytest.mark.parametrize("refusal", [
    lambda: httpx.Response(429, headers={"Retry-After": "1"}, json={"error": "too_many_active_backtests"}),
    lambda: httpx.Response(503, headers={"Retry-After": "1"}),
])
async def test_a_throttled_request_does_not_hold_its_slot_while_waiting(refusal, monkeypatch):
    # A capacity refusal or a 5xx delays only its own retry, outside the slot.
    # (A request-rate 429 holds back every request instead: see below.)
    monkeypatch.setattr(DteSpxClient, "_backoff", staticmethod(lambda attempt: 1.0))
    done = []

    def handler(request):
        if request.url.path == "/slow" and not done:
            done.append("slow-refused")
            return refusal()
        return httpx.Response(200, json={})

    client = client_for(handler, concurrency=1, max_retries=2)
    started = time.monotonic()
    slow = asyncio.ensure_future(client._request("GET", "/slow"))
    await until(lambda: done)                    # slow got its 429 and now waits 1 s ...
    await asyncio.wait_for(client._request("GET", "/fast"), 0.8)   # ... without the only slot
    fast_at = time.monotonic() - started
    assert not slow.done()
    await asyncio.wait_for(slow, 5)
    assert fast_at < 0.9 and time.monotonic() - started >= 1.0
    await client.close()


@pytest.mark.asyncio
async def test_api_concurrency_8_does_not_starve_16_polls():
    on_wire = 0
    peak = 0

    async def handler(request):
        nonlocal on_wire, peak
        on_wire += 1
        peak = max(peak, on_wire)
        await asyncio.sleep(0.05)
        on_wire -= 1
        return httpx.Response(200, json={"snapshot": {"exec_status": "running", "covered_days": 1,
                                                      "total_sessions": 10}})

    client = client_for(handler, concurrency=8)
    started = time.monotonic()
    results = await asyncio.gather(*(client.preview_results(f"h{i}") for i in range(16)))
    elapsed = time.monotonic() - started
    assert all(r.status == "processing" for r in results)
    assert peak == 8              # the cap holds ...
    assert elapsed < 2.0          # ... and 16 polls take about two round trips, not a queue of minutes
    await client.close()


# ---------------------------------------------------------------------------
# HTTP client: one re-login for many 401s, request-rate 429s hold everyone back
# ---------------------------------------------------------------------------


class _MemStore:
    def __init__(self):
        self.creds = ("user@example.invalid", "pw-not-logged")

    def save(self, email, password):
        self.creds = (email, password)

    def load(self):
        return self.creds

    def clear(self):
        self.creds = None


class _AuthPlatform:
    """Token-checking MockTransport handler; ``single_session``: a login ends older sessions."""

    def __init__(self, single_session=True, login_ok=True, login_delay=0.02):
        self.valid = set()
        self.logins = 0
        self.seq = 0
        self.single_session = single_session
        self.login_ok = login_ok
        self.login_delay = login_delay
        self.seen_tokens: list[str] = []

    async def __call__(self, request):
        if request.url.path == "/auth/sessions":
            self.logins += 1
            await asyncio.sleep(self.login_delay)
            if not self.login_ok:
                return httpx.Response(429, json={"error": "too_many_logins"})
            self.seq += 1
            token = f"tok-{self.seq}"
            self.valid = {token} if self.single_session else self.valid | {token}
            return httpx.Response(200, json={"token": token})
        await asyncio.sleep(0.005)
        token = request.headers.get("Authorization")
        self.seen_tokens.append(token)
        if token not in self.valid:
            return httpx.Response(401, json={"error": "unauthorized"})
        return httpx.Response(200, json={"snapshot": {"exec_status": "running", "covered_days": 1,
                                                      "total_sessions": 10}})


def auth_client(handler, **kwargs):
    client = DteSpxClient(token="tok-expired", base_url="https://api.example.invalid",
                          credential_store=_MemStore(), **kwargs)
    client._auth.set_credentials("user@example.invalid", "pw-not-logged")
    client._http = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://api.example.invalid")
    return client


@pytest.mark.asyncio
@pytest.mark.parametrize("requests_count", [10, 20])
@pytest.mark.parametrize("single_session", [True, False])
async def test_concurrent_401s_log_in_exactly_once(requests_count, single_session, caplog):
    platform = _AuthPlatform(single_session=single_session)
    client = auth_client(platform, max_retries=3, concurrency=8)
    with caplog.at_level(logging.WARNING):
        results = await asyncio.gather(*(client.preview_results(f"h{i}") for i in range(requests_count)),
                                       return_exceptions=True)
    assert [r for r in results if isinstance(r, BaseException)] == []
    assert platform.logins == 1 and client.logins == 1
    assert client.retry_stats["by_kind"]["relogin"] == 1        # counted once, for the login that happened
    assert len([r for r in caplog.records if "logged in again" in r.getMessage()]) == 1
    assert "pw-not-logged" not in caplog.text and "tok-" not in caplog.text
    await client.close()


@pytest.mark.asyncio
async def test_a_failed_relogin_is_not_repeated_by_every_waiting_request():
    platform = _AuthPlatform(login_ok=False)
    client = auth_client(platform, max_retries=3, concurrency=8)
    results = await asyncio.gather(*(client._request("GET", f"/r{i}") for i in range(10)), return_exceptions=True)
    assert all(isinstance(r, AuthError) for r in results), results
    assert platform.logins == 1                                  # one login attempt, not 10
    assert client.retry_stats["by_kind"]["relogin"] == 0         # a failed re-login is not counted
    await client.close()


@pytest.mark.asyncio
async def test_a_401_on_the_last_attempt_does_not_log_in(no_sleep):
    answers = iter([httpx.Response(503), httpx.Response(401)])
    logins = []

    def handler(request):
        if request.url.path == "/auth/sessions":
            logins.append(1)
            return httpx.Response(200, json={"token": "new"})
        return next(answers)

    client = auth_client(handler, max_retries=1)
    with pytest.raises(AuthError, match="last attempt"):
        await client._request("GET", "/user")
    assert logins == [] and client.retry_stats["exhausted"] == 1
    await client.close()


@pytest.mark.asyncio
async def test_a_retry_carries_the_token_another_request_just_obtained(monkeypatch):
    # B is in a 5xx back-off when A's 401 triggers the one re-login: B's retry
    # must use the new token instead of the expired one (and log in again).
    platform = _AuthPlatform(single_session=True)
    platform.valid = {"tok-expired"}
    b_calls = []
    real = platform.__call__

    async def handler(request):
        if request.url.path == "/b" and not b_calls:
            b_calls.append(1)
            return httpx.Response(503)
        return await real(request)

    client = auth_client(handler, max_retries=3)
    real_sleep = asyncio.sleep

    async def short_sleep(seconds, *args, **kwargs):
        await real_sleep(min(seconds, 0.05))

    monkeypatch.setattr(asyncio, "sleep", short_sleep)

    async def a():
        await real_sleep(0.01)
        platform.valid = set()                   # the token expires now
        return await client._request("GET", "/a")

    await asyncio.gather(client._request("GET", "/b"), a())
    assert platform.logins == 1
    await client.close()


@pytest.mark.asyncio
async def test_a_request_rate_429_holds_back_every_request_of_the_client():
    sent = []
    started = time.monotonic()

    def handler(request):
        sent.append((request.url.path, time.monotonic() - started))
        if request.url.path == "/first" and len(sent) == 1:
            return httpx.Response(429, headers={"Retry-After": "0.4"}, json={"error": "rate_limited"})
        return httpx.Response(200, json={})

    client = client_for(handler, max_retries=2)
    first = asyncio.ensure_future(client._request("GET", "/first"))
    await until(lambda: client._not_before > 0)
    await client._request("GET", "/other")       # waits for the advertised window too
    await first
    other_at = [t for path, t in sent if path == "/other"][0]
    assert other_at >= 0.35, sent
    await client.close()


@pytest.mark.asyncio
async def test_capacity_429s_are_logged_at_info_and_not_counted_as_exhausted(no_sleep, caplog):
    # A request other than a submission retries a capacity refusal itself, quietly.
    body = {"error": {"code": "too_many_active_backtests", "message": "3 active"}}
    client = client_for(lambda r: httpx.Response(429, json=body), max_retries=3)
    with caplog.at_level(logging.INFO), pytest.raises(RateLimitError) as info:
        await client._request("POST", "/strategies/validate", json_data={"source": "A = 1"})
    assert info.value.code == "too_many_active_backtests"
    records = _retry_lines(caplog)
    assert records and all(r.levelno == logging.INFO for r in records)
    assert "giving up" not in caplog.text
    stats = client.retry_stats
    assert stats["by_kind"]["rate_limited"] == 3 and stats["exhausted"] == 0
    # An object-shaped capacity code still gets the capacity minimum wait.
    assert all(wait >= 3.0 for wait in no_sleep), no_sleep
    await client.close()


@pytest.mark.asyncio
async def test_a_refused_submission_reaches_the_caller_on_its_first_429(no_sleep, caplog):
    body = {"error": {"code": "too_many_active_backtests", "message": "3 active"}}
    posts = []

    def handler(request):
        posts.append(request)
        return httpx.Response(429, headers={"Retry-After": "7"}, json=body)

    client = client_for(handler, max_retries=3)
    with caplog.at_level(logging.INFO), pytest.raises(RateLimitError) as info:
        await client.preview_strategy(source="A = 1")
    assert len(posts) == 1 and no_sleep == [] and info.value.retry_after == 7.0
    assert info.value.code == "too_many_active_backtests"
    (line,) = _retry_lines(caplog)
    assert line.levelno == logging.INFO and "not retried here" in line.getMessage()
    assert client.retry_stats["total"] == 0 and client.retry_stats["exhausted"] == 0
    assert client._not_before == 0.0             # no client-wide hold-off: polls go on
    assert TOKEN not in caplog.text and "A = 1" not in caplog.text
    await client.close()


# ---------------------------------------------------------------------------
# Polling: an authentication error never leaves a backtest running
# ---------------------------------------------------------------------------


class _AuthFailingPlatform(FlightPlatform):
    def __init__(self, failures, **kwargs):
        super().__init__(**kwargs)
        self.failures = failures
        self.polls = 0

    async def preview_results(self, source_hash):
        self.polls += 1
        if self.failures:
            self.failures -= 1
            raise AuthError("Authentication failed and relogin unsuccessful")
        return await super().preview_results(source_hash)


@pytest.mark.asyncio
async def test_a_short_auth_failure_while_polling_is_retried(db, monkeypatch):
    platform = _AuthFailingPlatform(failures=2)
    manager = make_manager(db, platform)
    monkeypatch.setattr(asyncio, "sleep", _no_wait)
    uuids = strategies(db, 1)
    batch = await run_sweep(manager, db, uuids, grid_spec(uuids, concurrency=2))
    row = batch_row(db, batch)
    assert (row["status"], row["completed_count"], row["failed_count"]) == ("completed", 1, 0)
    assert platform.polls == 3 and platform.abandoned == []


@pytest.mark.asyncio
@pytest.mark.parametrize("concurrency", [1, 3])
async def test_a_lasting_auth_failure_while_polling_abandons_the_backtest(db, monkeypatch, concurrency):
    platform = _AuthFailingPlatform(failures=100)
    manager = make_manager(db, platform)
    monkeypatch.setattr(asyncio, "sleep", _no_wait)
    uuids = strategies(db, 2)
    batch = await run_sweep(manager, db, uuids, grid_spec(uuids, concurrency=concurrency))
    row = batch_row(db, batch)
    assert row["status"] == "failed" and row["failed_count"] == 2
    assert "authentication failed on 4 polls in a row" in row["error_message"]
    assert sorted(platform.abandoned) == platform.submitted_hashes()       # nothing left on the platform
    assert manager.platform_stats()["backtests_in_flight"] == 0


@pytest.mark.asyncio
async def test_any_unexpected_polling_error_abandons_the_backtest(db):
    class Broken(FlightPlatform):
        async def preview_results(self, source_hash):
            raise KeyError("results")

    platform = Broken()
    manager = make_manager(db, platform)
    uuids = strategies(db, 1)
    batch = await run_sweep(manager, db, uuids, grid_spec(uuids, concurrency=1))
    assert batch_row(db, batch)["failed_count"] == 1
    assert platform.abandoned == platform.submitted_hashes()


async def _no_wait(seconds, *args, **kwargs):
    await _real_sleep(0)


_real_sleep = asyncio.sleep


# ---------------------------------------------------------------------------
# A token expiring mid-sweep at concurrency 10: one login, nothing left behind
# ---------------------------------------------------------------------------


def test_a_token_expiring_mid_sweep_logs_in_once_and_fails_nothing(tmp_path):
    state = {"valid": {"tok-0"}, "logins": 0, "seq": 0, "done_at": {}, "abandoned": set()}

    async def handler(request):
        now = asyncio.get_running_loop().time()
        if now >= 1000:
            state["valid"].discard("tok-0")          # the first token expires mid-run
        if request.url.path == "/auth/sessions":
            state["logins"] += 1
            await asyncio.sleep(0.5)
            state["seq"] += 1
            token = f"tok-{state['seq']}"
            state["valid"] = {token}                 # a new login ends older sessions
            return httpx.Response(200, json={"token": token})
        await asyncio.sleep(0.2)
        if request.headers.get("Authorization") not in state["valid"]:
            return httpx.Response(401, json={"error": "unauthorized"})
        if request.url.path == "/strategies/preview":
            source_hash = f"h{len(state['done_at']) + 1}"
            state["done_at"][source_hash] = now + 400
            return httpx.Response(200, json={"source_hash": source_hash, "status": "queued"})
        if request.url.path == "/strategies/preview/abandon":
            state["abandoned"].add(json.loads(request.content)["source_hash"])
            return httpx.Response(200, json={})
        source_hash = request.url.path.split("/")[3]
        if now < state["done_at"][source_hash]:
            return httpx.Response(200, json={"snapshot": {"source_hash": source_hash, "exec_status": "running",
                                                          "covered_days": 0, "total_sessions": 60}})
        return httpx.Response(200, json=MockDteSpxClient.synthetic_snapshot(source_hash, source_hash))

    async def scenario():
        database = Database(tmp_path / "relogin.db")
        database.initialize()
        client = DteSpxClient(token="tok-0", base_url="https://api.example.invalid", credential_store=_MemStore(),
                              max_retries=3, concurrency=8)
        client._auth.set_credentials("user@example.invalid", "pw-not-logged")
        client._http = httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                         base_url="https://api.example.invalid")
        try:
            manager = OptimizerManager(api_client_factory=lambda: client, db=database)
            manager._generate_code = fake_generate
            uuids = strategies(database, 30)
            batch = make_batch(database, uuids, concurrency=10)
            await manager.start_sweep(batch, grid_spec(uuids, concurrency=10))
            return database.get_sweep_batch(batch)
        finally:
            await client.close()
            database.close()

    row = run_virtual(scenario)
    assert (row["status"], row["completed_count"], row["failed_count"]) == ("completed", 30, 0)
    assert state["logins"] == 1 and state["abandoned"] == set()


# ---------------------------------------------------------------------------
# Strategies sharing slots: the right strategy is blamed; timeouts leave starvation out
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_twin_reraising_the_owners_error_names_the_owner(db, monkeypatch):
    # Two rows with one strategy_id share both candidates. The owner's first
    # candidate raises while its second is still on the platform, so the
    # owner's search is slower to unwind (it abandons the second) than the
    # twin's, which re-raises the same error from its own search first.
    first_done = asyncio.Event()

    class Platform(FlightPlatform):
        async def preview_results(self, source_hash):
            if params_of(self._sources[source_hash])["SHORT_PUT_DELTA"] == 0.2:
                await asyncio.Event().wait()            # still running when the error happens
            await first_done.wait()
            return await super().preview_results(source_hash)

    platform = Platform()
    manager = make_manager(db, platform)
    owner = make_strategy(db, strategy_id="shared", name="Owner")
    twin = _clone_strategy(db, owner, "shared-copy")
    db.conn.execute("UPDATE strategies SET name = 'Twin' WHERE id = ?", (twin,))
    db.conn.commit()
    raised = []
    run_strategy = OptimizerManager._run_strategy

    async def spy(self, run, entry, index):
        try:
            return await run_strategy(self, run, entry, index)
        except Exception as exc:
            raised.append((entry.name, getattr(exc, "_sweep_strategy", None)))
            raise

    def save(*args, **kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(OptimizerManager, "_run_strategy", spy)
    batch = make_batch(db, [owner, twin], concurrency=2)
    task = manager.start_sweep(batch, grid_spec([owner, twin], values=(0.1, 0.2), concurrency=2))
    await until(lambda: platform.calls == 2)
    await asyncio.sleep(0.05)                    # the twin now waits for both of the owner's backtests
    monkeypatch.setattr(db, "save_backtest_run", save)
    first_done.set()
    await asyncio.wait_for(task, 10)
    monkeypatch.undo()
    row = batch_row(db, batch)
    assert raised and raised[0] == ("Twin", "Owner")            # the twin's search raised first ...
    assert row["status"] == "failed"
    assert row["error_message"] == "Strategy 'Owner': RuntimeError: disk full"   # ... but the owner is named
    assert sorted(platform.abandoned) == platform.submitted_hashes()[1:]


def test_a_strategy_clock_leaves_out_time_starved_of_slots():
    from backend.optimizers.manager import _StrategyClock

    now = [100.0]
    clock = _StrategyClock(lambda: now[0])
    start = clock()
    clock.change(waiting=1)                      # its first candidate waits for a slot ...
    now[0] += 50
    assert clock() - start == 0                  # ... which does not count
    clock.change(waiting=-1, holding=1)          # granted
    now[0] += 10
    clock.change(waiting=1)                      # a second one waits while the first holds: counts
    now[0] += 5
    assert clock() - start == 15
    clock.change(holding=-1)                     # only waiting again: stops
    now[0] += 30
    assert clock() - start == 15


@pytest.mark.asyncio
async def test_slot_tickets_keep_the_strategy_clock_informed():
    from backend.optimizers.manager import _StrategyClock

    slots = _PlatformSlots(1)
    other = await slots.acquire(0)
    clock = _StrategyClock(time.monotonic)
    waiting = asyncio.ensure_future(slots.acquire(1, clock))
    await asyncio.sleep(0)
    assert (clock.waiting, clock.holding) == (1, 0)          # starved: its clock stands still
    slots.release(other)
    ticket = await waiting
    assert (clock.waiting, clock.holding) == (0, 1)
    refused = asyncio.ensure_future(ticket.refused(60.0))
    await asyncio.sleep(0)
    assert (clock.waiting, clock.holding) == (1, 0)          # waiting for the platform counts as starved
    refused.cancel()
    await asyncio.gather(refused, return_exceptions=True)
    slots.release(ticket)
    assert (clock.waiting, clock.holding) == (0, 0) and slots.in_use == 0 and slots.waiting == 0


@pytest.mark.asyncio
async def test_strategies_sharing_slots_get_their_own_timeout_clocks(db, monkeypatch):
    from backend.optimizers.manager import _StrategyClock

    clocks = []
    original = OptimizerManager._optimizer_for

    def spy(self, spec, index, clock=None):
        clocks.append(clock)
        return original(self, spec, index, clock=clock)

    monkeypatch.setattr(OptimizerManager, "_optimizer_for", spy)
    platform = FlightPlatform(delay=0.005)
    manager = make_manager(db, platform)
    uuids = strategies(db, 3)
    await run_sweep(manager, db, uuids, grid_spec(uuids, concurrency=2))
    assert len(clocks) == 3 and all(isinstance(c, _StrategyClock) for c in clocks)
    assert len({id(c) for c in clocks}) == 3
    # Every candidate has left its slot: no clock is stuck waiting or holding.
    assert all((c.waiting, c.holding) == (0, 0) for c in clocks)


# ---------------------------------------------------------------------------
# Visibility: server log and /api/system/status
# ---------------------------------------------------------------------------


def test_app_loggers_reach_the_server_log_when_nothing_else_is_configured(monkeypatch, capsys):
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", [])
    loggers = [logging.getLogger(name) for name in main._APP_LOGGERS]
    saved = [(lg, list(lg.handlers), lg.level) for lg in loggers]
    try:
        main._configure_app_logging("info")
        main._configure_app_logging("info")      # idempotent
        assert all(len([h for h in lg.handlers if getattr(h, "_backtester_console", False)]) == 1
                   for lg in loggers)
        logging.getLogger("packages.zerodtespx_api.dtespx_client.client").warning("Platform API retry (test)")
        logging.getLogger("backend.optimizers.manager").info("Sweep 1: strategies done")
        err = capsys.readouterr().err
        assert "WARNING" in err and "packages.zerodtespx_api.dtespx_client.client: Platform API retry (test)" in err
        assert "backend.optimizers.manager: Sweep 1: strategies done" in err
    finally:
        for lg, handlers, level in saved:
            lg.handlers[:] = handlers
            lg.setLevel(level)


def test_app_logging_leaves_a_configured_root_alone(monkeypatch):
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", [logging.NullHandler()])
    before = [list(logging.getLogger(n).handlers) for n in main._APP_LOGGERS]
    main._configure_app_logging("info")
    assert [list(logging.getLogger(n).handlers) for n in main._APP_LOGGERS] == before


def test_system_status_exposes_retries_and_platform_gauges(api, monkeypatch):
    client = DteSpxClient(token=TOKEN)
    client._retry_counts["rate_limited"] = 3
    monkeypatch.setattr(main.app.state, "api_client", client)
    monkeypatch.setattr(main.optimizer_manager, "capacity_refusals", 5)
    body = api.get("/api/system/status").json()
    assert body["api_retries"]["by_kind"]["rate_limited"] == 3 and body["api_retries"]["total"] == 3
    assert (body["capacity_refusals"], body["backtests_in_flight"], body["submissions_waiting"]) == (5, 0, 0)
    main.app.state.api_client = ParamPlatform()   # no retry_stats (mock-like); monkeypatch removes it after
    assert api.get("/api/system/status").json()["api_retries"] is None
    asyncio.run(client.close())
