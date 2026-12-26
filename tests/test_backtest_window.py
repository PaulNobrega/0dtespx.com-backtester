"""Backtest window per run: storage, backfill, API, export/import, sweeps, plan warning.

The platform backtests every session it has; that window grows by one session
per trading day, so a run completed on an earlier day covers fewer sessions.
Each completed run stores the window its raw payload reports
(``backend.metrics.WINDOW_COLUMNS``); the API serves it per run, per sweep
(aggregate) and as the newest window seen; the plan preview and the launch
warn when cached runs they reuse end before the newest window.

Payload fixtures follow the live results snapshot: ``date_from`` /
``date_to``, ``window_from`` / ``window_to``, ``window_label`` ("all trading
sessions"), ``total_sessions``, ``covered_days``, ``session_dates``,
``new_sessions_available``, ``update_allowed`` and ``slippage_setting``
("0.05"), with the real session calendar of ``fixtures/live_baseline_sessions.json``.
"""

from __future__ import annotations

import csv
import io
import json
import sqlite3
import time
import zlib
from datetime import date
from pathlib import Path

import pytest

from backend import database as database_module
from backend import main
from backend.database import Database
from backend.metrics import METRICS_VERSION, WINDOW_COLUMNS, backtest_window, compute_run_metrics
from backend.optimizers.manager import stale_cache_summary, stale_cache_warning
from packages.zerodtespx_api.dtespx_client.client import parse_preview_payload
from packages.zerodtespx_api.dtespx_client.mock import MockDteSpxClient
from sweep_fakes import ParamPlatform, fake_generate, make_strategy

FIXTURE = Path(__file__).parent / "fixtures" / "live_baseline_sessions.json"
#: Real platform sessions 2022-06-16 .. 2026-12-18 (1,051).
SESSIONS = [day for day, _pnl in json.loads(FIXTURE.read_text(encoding="utf-8"))["sessions"]]
OLD_END = SESSIONS[-1]                       # 2026-12-18
NEW_SESSIONS = [*SESSIONS, "2026-12-21", "2026-12-22"]
NEW_END = NEW_SESSIONS[-1]                   # 2026-12-22
TERMINAL = ("completed", "failed", "cancelled")


def live_payload(sessions=SESSIONS, flat=False, **overrides):
    """A results body shaped like the live platform's (``{"snapshot": {...}}``)."""
    snapshot = {
        "source_hash": "a1b2c3",
        "exec_status": "idle",
        "date_from": sessions[0],
        "date_to": sessions[-1],
        "window_from": sessions[0],
        "window_to": sessions[-1],
        "window_label": "all trading sessions",
        "total_sessions": len(sessions),
        "covered_days": len(sessions),
        "session_dates": list(sessions),
        "new_sessions_available": 0,
        "update_allowed": False,
        "slippage_setting": "0.05",
        "results": {
            "metrics": {"ending_nlv": "100250", "total_return": "0.0025", "n_trading_days": len(sessions)},
            "days": [{"date": d, "net_pnl": "1", "gross_pnl": "1", "fees": "0", "num_filled": 0,
                      "num_orders": 0} for d in sessions[-3:]],
        },
    }
    snapshot.update(overrides)
    return snapshot if flat else {"snapshot": snapshot}


def window_of(sessions, label="all trading sessions", slippage="0.05"):
    return {"window_from": sessions[0], "window_to": sessions[-1], "window_label": label,
            "window_sessions": len(sessions), "slippage_setting": slippage}


EMPTY_WINDOW = dict.fromkeys(WINDOW_COLUMNS)


def metrics():
    return compute_run_metrics(
        platform_metrics={"starting_capital": "100000"},
        days=[{"date": "2026-12-17", "net_pnl": "100"}, {"date": "2026-12-18", "net_pnl": "-40"}],
    )


def seed(db, param_hash, *, raw=None, status="completed", data_source="live", batch_id=None, window=None):
    return db.save_backtest_run(
        batch_id=batch_id, param_hash=param_hash, strategy_id="strat", params={"X": param_hash},
        starlark_code=f"# {param_hash}", status=status,
        metrics=metrics() if status == "completed" else None, raw_response=raw,
        error_message=None if status == "completed" else "platform said no",
        data_source=data_source, window=window,
    )


def stored_window(db, run_id):
    row = db.get_backtest_run(run_id)
    return {c: row[c] for c in WINDOW_COLUMNS}


# ---------------------------------------------------------------------------
# Payload -> window
# ---------------------------------------------------------------------------


class TestPayloadWindow:
    def test_live_snapshot(self):
        assert backtest_window(live_payload()) == window_of(SESSIONS)
        assert window_of(SESSIONS)["window_sessions"] == 1051

    def test_flat_payload_shape(self):
        assert backtest_window(live_payload(flat=True)) == window_of(SESSIONS)

    def test_window_fields_win_over_date_range_and_session_dates(self):
        raw = live_payload(date_from="2020-01-02", date_to="2020-02-03", session_dates=["2021-01-04"])
        assert backtest_window(raw) == window_of(SESSIONS)

    def test_fallbacks_date_range_then_session_dates(self):
        raw = live_payload(window_from=None, window_to=None)
        assert backtest_window(raw)["window_from"] == SESSIONS[0]
        assert backtest_window(raw)["window_to"] == OLD_END
        raw = live_payload(window_from=None, window_to=None, date_from=None, date_to=None, total_sessions=None)
        window = backtest_window(raw)
        assert (window["window_from"], window["window_to"], window["window_sessions"]) == (
            SESSIONS[0], OLD_END, len(SESSIONS))

    @pytest.mark.parametrize("value, expected", [(1049, 1049), ("1049", 1049), (1049.0, 1049), ("1049.0", 1049),
                                                 (10.7, None), ("10.5", None), (-1, None), (True, None)])
    def test_session_counts_are_whole_numbers(self, value, expected):
        raw = live_payload(total_sessions=value, session_dates=None)   # no fallback to the dates' count
        assert backtest_window(raw)["window_sessions"] == expected

    def test_values_are_normalised(self):
        raw = live_payload(window_from="2022-06-16T00:00:00Z", window_to="2026-12-22T21:00:00+00:00",
                           total_sessions="1049", slippage_setting=0.05, window_label="  all trading sessions ")
        assert backtest_window(raw) == {
            "window_from": "2022-06-16", "window_to": "2026-12-22", "window_label": "all trading sessions",
            "window_sessions": 1049, "slippage_setting": "0.05"}

    @pytest.mark.parametrize("raw", [None, [], "text", {"source_hash": "x"}, {"fake": True}, {"snapshot": None}])
    def test_payloads_without_a_window(self, raw):
        assert backtest_window(raw) == EMPTY_WINDOW

    def test_unusable_values_are_dropped(self):
        raw = live_payload(window_from="16/06/2022", window_to=20261222, total_sessions=-3,
                           window_label={"x": 1}, slippage_setting=True, session_dates="2026-12-22",
                           date_from=None, date_to=None)
        assert backtest_window(raw) == EMPTY_WINDOW

    def test_mock_payload_has_a_realistic_window(self):
        payload = MockDteSpxClient.synthetic_snapshot("A = 1", "h")
        snapshot = payload["snapshot"]
        days = [d["date"] for d in snapshot["results"]["days"]]
        assert snapshot["session_dates"] == days and len(days) == MockDteSpxClient.MOCK_SESSIONS
        assert (snapshot["date_from"], snapshot["date_to"]) == (days[0], days[-1])
        assert snapshot["update_allowed"] is False and snapshot["new_sessions_available"] == 0
        assert backtest_window(payload) == window_of(days)
        # The parsed results keep the payload, so a mock run stores this window.
        parsed = parse_preview_payload(payload, "h")
        assert parsed.status == "completed" and backtest_window(parsed.raw) == window_of(days)


# ---------------------------------------------------------------------------
# Storage rules
# ---------------------------------------------------------------------------


class TestStorage:
    def test_completed_run_stores_the_payload_window(self, api):
        run_id = seed(api.db, "h1", raw=live_payload())
        assert stored_window(api.db, run_id) == window_of(SESSIONS)

    def test_large_payloads_are_stored_compressed_and_still_read(self, api):
        run_id = seed(api.db, "h1", raw=live_payload())
        row = api.db.get_backtest_run(run_id)
        assert row["raw_preview_response_z"] is not None and row["raw_preview_response_json"] is None

    def test_failed_runs_and_payloads_without_a_window_store_nulls(self, api):
        failed = seed(api.db, "f", raw=live_payload(), status="failed")
        bare = seed(api.db, "b", raw={"snapshot": {"source_hash": "b"}})
        none = seed(api.db, "n", raw=None)
        for run_id in (failed, bare, none):
            assert stored_window(api.db, run_id) == EMPTY_WINDOW

    def test_given_window_overrides_the_payload_field_by_field(self, api):
        run_id = seed(api.db, "h1", raw=live_payload(), window={"window_to": "2026-12-19", "window_sessions": None})
        assert stored_window(api.db, run_id) == {**window_of(SESSIONS), "window_to": "2026-12-19"}

    def test_rerun_refreshes_the_window(self, api):
        run_id = seed(api.db, "h1", raw=live_payload())
        assert seed(api.db, "h1", raw=live_payload(NEW_SESSIONS)) == run_id
        assert stored_window(api.db, run_id) == window_of(NEW_SESSIONS)

    def test_kept_results_keep_their_window(self, api):
        run_id = seed(api.db, "h1", raw=live_payload())
        seed(api.db, "h1", raw=live_payload(NEW_SESSIONS), status="failed")        # failure never replaces
        seed(api.db, "h1", raw=live_payload(NEW_SESSIONS), data_source="mock")     # mock never replaces live
        assert stored_window(api.db, run_id) == window_of(SESSIONS)

    def test_window_columns_are_sortable(self, api):
        seed(api.db, "new", raw=live_payload(NEW_SESSIONS))
        seed(api.db, "old", raw=live_payload())
        seed(api.db, "none", raw=None)
        rows = api.get("/api/runs", params={"sort": "window_to", "order": "desc"}).json()["runs"]
        assert [r["window_to"] for r in rows] == [NEW_END, OLD_END, None]   # unknown sorts last
        rows = api.get("/api/runs", params={"sort": "window_sessions", "order": "asc"}).json()["runs"]
        assert [r["window_sessions"] for r in rows] == [1051, 1053, None]


# ---------------------------------------------------------------------------
# Migration and backfill
# ---------------------------------------------------------------------------

#: The schema this change adds to backtest_runs.
NEW_COLUMNS = (*WINDOW_COLUMNS, "window_scanned")


def old_schema_copy(path: Path) -> None:
    """A database as the previous backtester left it: no window columns, no index."""
    current = Database(path)
    current.initialize()
    current.conn.execute("DROP INDEX IF EXISTS idx_window_to")
    for column in NEW_COLUMNS:
        current.conn.execute(f"ALTER TABLE backtest_runs DROP COLUMN {column}")
    current.conn.commit()
    current.close()


def insert_legacy(path: Path, rows) -> None:
    """Rows written by the previous backtester (raw payload as text or zlib)."""
    conn = sqlite3.connect(path)
    for param_hash, status, raw, compress in rows:
        text = None if raw is None else (raw if isinstance(raw, str) else json.dumps(raw))
        blob = zlib.compress(text.encode()) if compress and text is not None else None
        if compress == "corrupt":
            blob, text = b"not zlib", None
        conn.execute(
            "INSERT INTO backtest_runs (param_hash, strategy_id, params_json, status, created_at,"
            " raw_preview_response_json, raw_preview_response_z, metrics_version, data_source)"
            " VALUES (?, 's', '{}', ?, '2026-12-20T00:00:00', ?, ?, ?, 'live')",
            (param_hash, status, None if blob else text, blob, METRICS_VERSION))
    conn.commit()
    conn.close()


LEGACY_ROWS = [
    # param_hash, status, raw payload, stored compressed?
    ("old_z", "completed", live_payload(), True),
    ("new_text", "completed", live_payload(NEW_SESSIONS[-3:], window_from=SESSIONS[0],
                                            total_sessions=len(NEW_SESSIONS)), False),
    ("flat", "completed", live_payload(flat=True), False),
    ("no_window", "completed", {"snapshot": {"source_hash": "x", "exec_status": "idle"}}, False),
    ("no_payload", "completed", None, False),
    ("not_json", "completed", "{truncated", False),
    ("corrupt", "completed", live_payload(), "corrupt"),
    ("failed", "failed", live_payload(), False),
]


class TestMigration:
    def test_old_schema_copy_lacks_the_columns(self, tmp_path):
        path = tmp_path / "old.db"
        old_schema_copy(path)
        conn = sqlite3.connect(path)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(backtest_runs)")}
        conn.close()
        assert not columns & set(NEW_COLUMNS) and "raw_preview_response_z" in columns

    def test_migration_adds_columns_and_backfills_from_raw_payloads(self, tmp_path):
        path = tmp_path / "old.db"
        old_schema_copy(path)
        insert_legacy(path, LEGACY_ROWS)
        database = Database(path)
        database.initialize()
        columns = {row[1] for row in database.conn.execute("PRAGMA table_info(backtest_runs)")}
        assert set(NEW_COLUMNS) <= columns
        indexes = {row[1] for row in database.conn.execute("PRAGMA index_list(backtest_runs)")}
        assert "idx_window_to" in indexes
        windows = {r["param_hash"]: {c: r[c] for c in WINDOW_COLUMNS}
                   for r in database.get_backtest_runs(limit=100)}
        assert windows["old_z"] == window_of(SESSIONS)                       # compressed payload
        assert windows["flat"] == window_of(SESSIONS)
        assert windows["new_text"] == {**window_of(NEW_SESSIONS)}
        for unknown in ("no_window", "no_payload", "not_json", "corrupt", "failed"):
            assert windows[unknown] == EMPTY_WINDOW, unknown
        # Each row is marked with the updated_at its window was read at ('' when null).
        marks = database.conn.execute("SELECT window_scanned, COALESCE(updated_at, '') FROM backtest_runs").fetchall()
        assert all(mark == updated for mark, updated in marks) and len(marks) == len(LEGACY_ROWS)
        assert pending(database) == 0
        # Metrics and payloads are untouched; nothing is flagged for a re-run.
        row = database.get_run_by_param_hash("old_z")
        assert row["metrics_version"] == METRICS_VERSION and row["raw_preview_response_z"] is not None
        database.close()

    def test_backfill_is_idempotent(self, tmp_path):
        path = tmp_path / "old.db"
        old_schema_copy(path)
        insert_legacy(path, LEGACY_ROWS)
        first = Database(path)
        first.initialize()
        before = [dict(r) for r in first.conn.execute("SELECT * FROM backtest_runs ORDER BY id")]
        assert first._backfill_windows() == 0
        first.close()
        second = Database(path)
        second.initialize()
        after = [dict(r) for r in second.conn.execute("SELECT * FROM backtest_runs ORDER BY id")]
        assert after == before
        second.close()

    def test_rows_written_later_by_an_older_backtester_are_backfilled_next_start(self, tmp_path):
        path = tmp_path / "db.db"
        first = Database(path)
        first.initialize()
        first.close()
        insert_legacy(path, [("late", "completed", live_payload(), False)])  # window_scanned stays NULL
        second = Database(path)
        second.initialize()
        assert stored_window(second, second.get_run_by_param_hash("late")["id"]) == window_of(SESSIONS)
        second.close()

    def test_a_row_resaved_by_an_older_backtester_is_read_again(self, tmp_path):
        """An older version re-saves the result and updated_at but not the window columns."""
        path = tmp_path / "db.db"
        database = Database(path)
        database.initialize()
        moved = seed(database, "moved", raw=live_payload())
        emptied = seed(database, "emptied", raw=live_payload())
        kept = seed(database, "kept", raw=live_payload())
        assert pending(database) == 0
        older_resave(database, moved, live_payload(NEW_SESSIONS), "2026-12-23T15:00:00+00:00")
        older_resave(database, emptied, {"snapshot": {"source_hash": "x"}}, "2026-12-23T15:00:01+00:00")
        assert pending(database) == 2
        database.close()
        reopened = Database(path)
        reopened.initialize()
        assert stored_window(reopened, moved) == window_of(NEW_SESSIONS)     # the new result's window
        assert stored_window(reopened, emptied) == EMPTY_WINDOW               # the old one no longer applies
        assert stored_window(reopened, kept) == window_of(SESSIONS)
        assert pending(reopened) == 0 and reopened._backfill_windows() == 0  # idempotent
        reopened.close()

    def test_saves_and_imports_never_need_a_rescan(self, api):
        db = api.db
        run_id = seed(db, "h1", raw=live_payload())
        seed(db, "h1", raw=live_payload(NEW_SESSIONS))                          # a re-run
        seed(db, "h1", raw=live_payload(), status="failed")                     # a failed attempt (result kept)
        assert pending(db) == 0
        rows = export(api)
        rows[0]["window_to"] = "2026-12-19"                                     # an exported override
        api.post("/api/runs/import", json={"runs": rows, "overwrite": True})
        assert pending(db) == 0 and db._backfill_windows() == 0
        assert stored_window(db, run_id)["window_to"] == "2026-12-19"

    def test_a_marker_from_an_earlier_build_counts_as_scanned(self, tmp_path):
        """Earlier builds declared window_scanned INTEGER and wrote 1: scanned, nothing to compare."""
        path = tmp_path / "db.db"
        database = Database(path)
        database.initialize()
        run_id = seed(database, "h", raw=live_payload())
        database.conn.execute("ALTER TABLE backtest_runs DROP COLUMN window_scanned")
        database.conn.execute("ALTER TABLE backtest_runs ADD COLUMN window_scanned INTEGER")
        database.conn.execute("UPDATE backtest_runs SET window_scanned = 1, updated_at = 'later' WHERE id = ?",
                              (run_id,))
        database.conn.commit()
        assert pending(database) == 0 and database._backfill_windows() == 0
        assert stored_window(database, run_id) == window_of(SESSIONS)
        # this build's markers are text, so they work in that column too
        later = seed(database, "h2", raw=live_payload())
        older_resave(database, later, live_payload(NEW_SESSIONS), "2026-12-23T15:00:00+00:00")
        assert pending(database) == 1 and database._backfill_windows() == 1
        assert stored_window(database, later) == window_of(NEW_SESSIONS) and pending(database) == 0
        database.close()

    def test_backfill_never_clears_a_stored_window(self, tmp_path):
        path = tmp_path / "db.db"
        database = Database(path)
        database.initialize()
        run_id = seed(database, "h", raw=live_payload())
        database.conn.execute("UPDATE backtest_runs SET window_scanned = NULL, raw_preview_response_z = NULL,"
                              " raw_preview_response_json = NULL WHERE id = ?", (run_id,))
        database.conn.commit()
        assert database._backfill_windows() == 0
        assert stored_window(database, run_id) == window_of(SESSIONS)
        database.close()

    def test_a_failing_backfill_never_fails_startup(self, tmp_path, monkeypatch, caplog):
        path = tmp_path / "old.db"
        old_schema_copy(path)
        insert_legacy(path, LEGACY_ROWS)

        def broken(self, batch_size=100):
            raise sqlite3.OperationalError("database is locked")

        original = Database._backfill_windows
        monkeypatch.setattr(Database, "_backfill_windows", broken)
        database = Database(path)
        with caplog.at_level("ERROR", logger="backend.database"):
            database.initialize()
        assert database._initialized
        assert "Could not backfill backtest windows" in caplog.text
        # The schema is migrated and usable; the rows wait for the next start.
        run_id = seed(database, "after", raw=live_payload())
        assert stored_window(database, run_id) == window_of(SESSIONS)
        assert database.conn.execute(
            "SELECT COUNT(*) FROM backtest_runs WHERE window_scanned IS NULL").fetchone()[0] == len(LEGACY_ROWS)
        database.close()
        monkeypatch.setattr(Database, "_backfill_windows", original)
        retry = Database(path)
        retry.initialize()
        assert stored_window(retry, retry.get_run_by_param_hash("old_z")["id"]) == window_of(SESSIONS)
        retry.close()

    def test_a_payload_that_breaks_the_reader_is_skipped(self, tmp_path, monkeypatch):
        path = tmp_path / "old.db"
        old_schema_copy(path)
        insert_legacy(path, LEGACY_ROWS[:2])
        calls = []

        def flaky(raw):
            calls.append(raw)
            if len(calls) == 1:
                raise RuntimeError("unexpected payload")
            return backtest_window(raw)

        monkeypatch.setattr(database_module, "backtest_window", flaky)
        database = Database(path)
        database.initialize()
        windows = {r["param_hash"]: r["window_to"] for r in database.get_backtest_runs(limit=10)}
        assert windows == {"old_z": None, "new_text": NEW_END}
        database.close()


def pending(db) -> int:
    """Rows the window backfill would (re)read."""
    return db.conn.execute(f"SELECT COUNT(*) FROM backtest_runs WHERE {database_module._WINDOW_PENDING}").fetchone()[0]


def older_resave(db, run_id, raw, updated_at):
    """What a backtester without the window columns writes when it re-runs a stored run."""
    db.conn.execute(
        "UPDATE backtest_runs SET status = 'completed', raw_preview_response_json = ?, raw_preview_response_z = NULL,"
        " updated_at = ? WHERE id = ?", (json.dumps(raw), updated_at, run_id))
    db.conn.commit()


# ---------------------------------------------------------------------------
# Runs API, latest window, export / import
# ---------------------------------------------------------------------------


class TestRunsApi:
    def test_list_and_detail_carry_the_window(self, api):
        run_id = seed(api.db, "h1", raw=live_payload())
        seed(api.db, "f", raw=None, status="failed")
        listed = {r["param_hash"]: r for r in api.get("/api/runs").json()["runs"]}
        detail = api.get(f"/api/runs/{run_id}").json()
        for row in (listed["h1"], detail):
            assert {c: row[c] for c in WINDOW_COLUMNS} == window_of(SESSIONS)
        assert detail["has_raw_response"] is True and detail["session_count"] == 2
        assert {c: listed["f"][c] for c in WINDOW_COLUMNS} == EMPTY_WINDOW

    def test_pareto_front_rows_carry_the_window(self, api):
        batch = api.db.create_sweep_batch(
            name="b", strategy_ids=["s"], sweep_mode="grid", objective_metric="total_pnl",
            objective_direction="maximize", budget_pct=100, overwrite_existing=False, concurrency=1,
            total_combinations=1, data_source="live")
        seed(api.db, "h1", raw=live_payload(), batch_id=batch)
        front = api.get(f"/api/sweeps/{batch}/pareto").json()["front"]
        assert front[0]["window_to"] == OLD_END and front[0]["window_sessions"] == 1051

    def test_latest_window(self, api):
        empty = api.get("/api/runs/latest-window", params={"data_source": "live"}).json()
        assert empty == {"data_source": "live", "run_id": None, **EMPTY_WINDOW, "completed_runs": 0,
                         "runs_on_latest": 0, "runs_before_latest": 0, "runs_without_window": 0}
        seed(api.db, "old1", raw=live_payload())
        seed(api.db, "old2", raw=live_payload())
        newest = seed(api.db, "new", raw=live_payload(NEW_SESSIONS))
        seed(api.db, "unknown", raw=None)
        seed(api.db, "failed", raw=live_payload(NEW_SESSIONS + ["2026-12-23"]), status="failed")
        seed(api.db, "mock", raw=live_payload(NEW_SESSIONS + ["2026-12-23"]), data_source="mock")
        latest = api.get("/api/runs/latest-window", params={"data_source": "live"}).json()
        assert latest == {"data_source": "live", "run_id": newest, **window_of(NEW_SESSIONS),
                          "completed_runs": 4, "runs_on_latest": 1, "runs_before_latest": 2,
                          "runs_without_window": 1}
        mock = api.get("/api/runs/latest-window", params={"data_source": "mock"}).json()
        assert mock["window_to"] == "2026-12-23" and mock["completed_runs"] == 1
        # Default: the data source sweeps use now (the test server runs the mock client).
        assert api.get("/api/runs/latest-window").json()["data_source"] == "mock"
        assert api.get("/api/runs/latest-window", params={"data_source": "other"}).status_code == 422

    def test_latest_window_prefers_a_run_that_records_label_and_slippage(self, api):
        full = seed(api.db, "full", raw=live_payload(NEW_SESSIONS))
        seed(api.db, "bare", raw=live_payload(NEW_SESSIONS, window_label=None, slippage_setting=None))
        latest = api.get("/api/runs/latest-window", params={"data_source": "live"}).json()
        assert latest["run_id"] == full and latest["window_label"] == "all trading sessions"
        assert latest["slippage_setting"] == "0.05" and latest["runs_on_latest"] == 2
        # more sessions on the same end still win over the recorded fields
        longer = seed(api.db, "longer", raw=live_payload(NEW_SESSIONS, window_label=None, total_sessions=2000))
        assert api.get("/api/runs/latest-window", params={"data_source": "live"}).json()["run_id"] == longer

    def test_latest_window_route_does_not_shadow_run_detail(self, api):
        run_id = seed(api.db, "h1", raw=live_payload())
        assert api.get(f"/api/runs/{run_id}").json()["id"] == run_id
        assert api.get("/api/runs/999999").status_code == 404


def export(api, **request):
    response = api.post("/api/runs/export", json={"format": "json", **request})
    assert response.status_code == 200, response.text
    return response.json()["runs"]


class TestExportImport:
    @pytest.mark.parametrize("include_raw", [True, False])
    def test_round_trip(self, api, include_raw):
        ids = [seed(api.db, "old", raw=live_payload()), seed(api.db, "new", raw=live_payload(NEW_SESSIONS)),
               seed(api.db, "unknown", raw=None)]
        before = {r["param_hash"]: r for r in api.get("/api/runs").json()["runs"]}
        rows = export(api, include_raw=include_raw)
        assert {r["param_hash"]: r["window_to"] for r in rows} == {"old": OLD_END, "new": NEW_END,
                                                                    "unknown": None}
        for run_id in ids:
            api.delete(f"/api/runs/{run_id}")
        result = api.post("/api/runs/import", json={"runs": rows}).json()
        assert result == {"imported": 3, "skipped": 0, "errors": []}
        after = {r["param_hash"]: r for r in api.get("/api/runs").json()["runs"]}
        for key in before:
            assert {c: after[key][c] for c in WINDOW_COLUMNS} == {c: before[key][c] for c in WINDOW_COLUMNS}
        assert export(api, include_raw=include_raw) == [
            {**row, "id": after[row["param_hash"]]["id"], "attempts": 1} for row in rows]

    def test_csv_export_has_the_window_columns(self, api):
        seed(api.db, "old", raw=live_payload())
        text = api.post("/api/runs/export", json={"format": "csv", "include_raw": False}).content.decode("utf-8-sig")
        rows = list(csv.DictReader(io.StringIO(text)))
        assert set(WINDOW_COLUMNS) <= set(rows[0])
        assert {c: rows[0][c] for c in WINDOW_COLUMNS} == {
            "window_from": SESSIONS[0], "window_to": OLD_END, "window_label": "all trading sessions",
            "window_sessions": "1051", "slippage_setting": "0.05"}

    def test_file_from_before_windows_takes_them_from_the_raw_payload(self, api):
        seed(api.db, "old", raw=live_payload())
        rows = export(api)
        for row in rows:
            for column in WINDOW_COLUMNS:
                row.pop(column)
        api.delete(f"/api/runs/{api.db.get_run_by_param_hash('old')['id']}")
        assert api.post("/api/runs/import", json={"runs": rows}).json()["imported"] == 1
        assert api.get("/api/runs").json()["runs"][0]["window_to"] == OLD_END

    def test_exported_fields_win_over_the_payload(self, api):
        seed(api.db, "old", raw=live_payload())
        rows = export(api)
        rows[0]["window_to"] = "2026-12-19"
        api.post("/api/runs/import", json={"runs": rows, "overwrite": True})
        assert api.get("/api/runs").json()["runs"][0]["window_to"] == "2026-12-19"

    @pytest.mark.parametrize("field, value", [("window_to", "18/12/2026"), ("window_from", 20220616),
                                              ("window_sessions", "many"), ("window_label", {"a": 1}),
                                              ("window_sessions", 10.7), ("window_sessions", "1049.5")])
    def test_invalid_window_fields_reject_the_row(self, api, field, value):
        seed(api.db, "old", raw=live_payload())
        rows = export(api)
        rows[0][field] = value
        result = api.post("/api/runs/import", json={"runs": rows, "overwrite": True}).json()
        assert result["imported"] == 0 and field in result["errors"][0]

    def test_an_impossible_window_cannot_become_the_newest(self, api):
        """A window ending in the future, or starting after it ends, is rejected (it would mark every run stale)."""
        seed(api.db, "a", raw=live_payload(NEW_SESSIONS))
        row = {"param_hash": "zz", "strategy_id": "s", "status": "completed", "data_source": "live",
               "params": {}, "starlark_code": "#", "window_to": "2999-01-01", "window_from": "2999-02-01",
               "window_sessions": 10.7}
        bad = [{**row, "window_sessions": 10}, {**row, "window_from": SESSIONS[0], "window_sessions": 10},
               {**row, "window_to": OLD_END, "window_from": NEW_END, "window_sessions": 10},
               {**row, "window_sessions": 10.7, "window_from": SESSIONS[0], "window_to": OLD_END}]
        result = api.post("/api/runs/import", json={"runs": bad}).json()
        assert result["imported"] == 0 and len(result["errors"]) == 4, result
        assert "is after window_to" in result["errors"][0] and "in the future" in result["errors"][1]
        assert "window_from 2026-12-22 is after window_to 2026-12-18" in result["errors"][2]
        assert "window_sessions must be a non-negative whole number, got 10.7" in result["errors"][3]
        latest = api.get("/api/runs/latest-window", params={"data_source": "live"}).json()
        assert latest["window_to"] == NEW_END and latest["runs_before_latest"] == 0

    def test_a_future_window_in_the_raw_payload_is_rejected_too(self, api):
        seed(api.db, "old", raw=live_payload())
        rows = export(api)
        for column in WINDOW_COLUMNS:
            rows[0].pop(column)
        raw = rows[0]["raw_preview_response"]
        raw = json.loads(raw) if isinstance(raw, str) else raw
        raw["snapshot"]["window_to"] = "2999-01-01"
        rows[0]["raw_preview_response"] = raw
        result = api.post("/api/runs/import", json={"runs": rows, "overwrite": True}).json()
        assert result["imported"] == 0
        assert "window_to 2999-01-01 is in the future" in result["errors"][0]
        assert "read from its raw_preview_response" in result["errors"][0]
        # a failed run stores no window, so its payload's window is not checked
        rows[0]["status"] = "failed"
        rows[0]["param_hash"] = "other"
        assert api.post("/api/runs/import", json={"runs": rows}).json()["imported"] == 1

    def test_window_limits(self):
        today = date(2026, 12, 23)
        ok = {"window_from": SESSIONS[0], "window_to": "2026-12-24", "window_sessions": 1049.0}
        assert main._import_window(ok, today=today) == {
            "window_from": SESSIONS[0], "window_to": "2026-12-24", "window_label": None,
            "window_sessions": 1049, "slippage_setting": None}                       # tomorrow, a whole 1049.0
        with pytest.raises(ValueError, match="in the future"):
            main._import_window({**ok, "window_to": "2026-12-25"}, today=today)
        with pytest.raises(ValueError, match="window_from 2026-12-24 is after window_to 2026-12-23"):
            main._import_window({"window_from": "2026-12-24"}, live_payload(window_to="2026-12-23"), today=today)
        assert main._import_window({}, live_payload(), today=today) is None             # the payload's window


# ---------------------------------------------------------------------------
# Sweeps: aggregate, plan warning, launch warning
# ---------------------------------------------------------------------------


class WindowPlatform(ParamPlatform):
    """ParamPlatform whose completed payloads carry the live window fields."""

    def __init__(self, sessions=SESSIONS, **kwargs):
        super().__init__(**kwargs)
        self.sessions = sessions

    async def preview_results(self, source_hash: str):
        result = await super().preview_results(source_hash)
        if result.status == "completed":
            result.raw = live_payload(self.sessions, source_hash=source_hash)
        return result


@pytest.fixture
def live(api, monkeypatch):
    platform = WindowPlatform()
    monkeypatch.setattr(main.app.state, "api_client", platform)
    monkeypatch.setattr(main.app.state, "logged_in", True)
    monkeypatch.setattr(main.optimizer_manager, "_generate_code", fake_generate)
    api.platform = platform
    api.strategy = make_strategy(api.db)
    return api


def body(uuids, deltas, **overrides):
    request = {
        "name": "t", "strategy_ids": list(uuids), "sweep_mode": "grid",
        "objective_metric": "total_pnl", "objective_direction": "maximize",
        "grid_params": {"SHORT_PUT_DELTA": {"values": list(deltas)}},
        "concurrency": 1, "budget_pct": 100,
    }
    request.update(overrides)
    return request


def launch(api, request):
    response = api.post("/api/sweeps", json=request)
    assert response.status_code == 200, response.text
    started = response.json()
    deadline = time.monotonic() + 30
    while api.get(f"/api/sweeps/{started['batch_id']}").json()["status"] not in TERMINAL:
        assert time.monotonic() < deadline, "sweep did not finish"
        time.sleep(0.02)
    return started, api.get(f"/api/sweeps/{started['batch_id']}").json()


def plan(api, request):
    response = api.post("/api/sweeps/plan", json=request)
    assert response.status_code == 200, response.text
    return response.json()


TWO_STALE = (f"2 cached runs end on {OLD_END}, before the newest platform window ending {NEW_END}; "
             f"tick Overwrite to re-run them.")


@pytest.fixture
def grown(live):
    """Two runs completed on the old window, then one on today's (grown) window."""
    _, old_batch = launch(live, body([live.strategy], [0.1, 0.2]))
    live.platform.sessions = NEW_SESSIONS
    _, new_batch = launch(live, body([live.strategy], [0.3]))
    assert old_batch["status"] == new_batch["status"] == "completed"
    live.old_batch, live.new_batch = old_batch, new_batch
    return live


class TestSweepWindows:
    def test_sweep_aggregate_of_one_window(self, grown):
        assert grown.old_batch["window"] == {
            "window_from": SESSIONS[0], "window_to": OLD_END, "window_to_min": OLD_END,
            "windows_differ": False, "runs_with_window": 2, "runs_without_window": 0}

    def test_sweep_aggregate_of_differing_windows_counts_cached_members(self, grown):
        _, batch = launch(grown, body([grown.strategy], [0.1, 0.2, 0.3]))
        assert batch["skipped_count"] == 3 and grown.platform.calls == 3   # all from cache
        assert batch["window"] == {
            "window_from": SESSIONS[0], "window_to": NEW_END, "window_to_min": OLD_END,
            "windows_differ": True, "runs_with_window": 3, "runs_without_window": 0}
        listed = {b["id"]: b["window"] for b in grown.get("/api/sweeps").json()}
        assert listed[batch["id"]] == batch["window"]
        assert listed[grown.new_batch["id"]]["window_to"] == NEW_END

    def test_sweep_without_completed_runs(self, live):
        live.platform.fail_when = lambda params: True
        _, batch = launch(live, body([live.strategy], [0.1]))
        assert batch["window"] == {"window_from": None, "window_to": None, "window_to_min": None,
                                   "windows_differ": False, "runs_with_window": 0, "runs_without_window": 0}

    def test_plan_warns_about_cached_runs_on_an_older_window(self, grown):
        preview = plan(grown, body([grown.strategy], [0.1, 0.2, 0.3]))
        assert preview["cached_total"] == 3
        assert preview["latest_window"]["window_to"] == NEW_END
        assert preview["latest_window"]["window_sessions"] == len(NEW_SESSIONS)
        assert preview["stale_cache"] == {"runs": 2, "exact": True, "window_to_min": OLD_END,
                                          "window_to_max": OLD_END, "latest_window_to": NEW_END,
                                          "unknown_window_runs": 0}
        assert preview["window_warning"] == TWO_STALE
        assert TWO_STALE in preview["warnings"]

    def test_launch_carries_the_same_warning(self, grown):
        request = body([grown.strategy], [0.1, 0.2, 0.3])
        preview = plan(grown, request)
        started, batch = launch(grown, request)
        for key in ("window_warning", "stale_cache", "latest_window"):
            assert started[key] == preview[key], key
        assert batch["skipped_count"] == 3   # the cache rule itself is unchanged

    def test_no_warning_with_overwrite_or_without_stale_hits(self, grown):
        overwrite = plan(grown, body([grown.strategy], [0.1, 0.2, 0.3], overwrite_existing=True))
        assert overwrite["stale_cache"] is None and overwrite["window_warning"] is None
        assert overwrite["latest_window"]["window_to"] == NEW_END
        fresh = plan(grown, body([grown.strategy], [0.3, 0.4]))
        assert fresh["stale_cache"] is None and fresh["window_warning"] is None
        assert not any("platform window" in w for w in fresh["warnings"])

    def test_overwrite_rerun_moves_runs_onto_the_newest_window(self, grown):
        started, batch = launch(grown, body([grown.strategy], [0.1, 0.2], overwrite_existing=True))
        assert started["window_warning"] is None and batch["completed_count"] == 2
        assert batch["window"]["window_to"] == batch["window"]["window_to_min"] == NEW_END
        assert plan(grown, body([grown.strategy], [0.1, 0.2, 0.3]))["window_warning"] is None
        latest = grown.get("/api/runs/latest-window", params={"data_source": "live"}).json()
        assert (latest["runs_on_latest"], latest["runs_before_latest"]) == (3, 0)

    def test_one_stale_run_and_runs_without_a_window(self, grown):
        grown.db.conn.execute(
            "UPDATE backtest_runs SET window_from = NULL, window_to = NULL, window_sessions = NULL "
            "WHERE id = (SELECT MIN(id) FROM backtest_runs)")
        grown.db.conn.commit()
        preview = plan(grown, body([grown.strategy], [0.1, 0.2, 0.3]))
        assert preview["stale_cache"]["runs"] == 1 and preview["stale_cache"]["unknown_window_runs"] == 1
        assert preview["window_warning"] == (
            f"1 cached run ends on {OLD_END}, before the newest platform window ending {NEW_END}; "
            f"tick Overwrite to re-run it. 1 cached run has no recorded backtest window and may end "
            f"before {NEW_END}; tick Overwrite to re-run it.")

    def test_adaptive_plan_gives_an_upper_bound(self, grown):
        request = body([grown.strategy], [0.1, 0.2, 0.3, 0.4, 0.5], sweep_mode="optuna",
                       optuna_params={"n_trials": 2, "seed": 3})
        preview = plan(grown, request)
        assert preview["strategies"][0]["cached"] is None          # not certain which trials run
        assert preview["stale_cache"]["runs"] == 2 and preview["stale_cache"]["exact"] is False
        assert preview["window_warning"] == (
            f"Up to 2 cached runs this sweep may reuse end on {OLD_END}, before the newest platform window "
            f"ending {NEW_END}; tick Overwrite to re-run them.")
        # Budget covering the whole space: every cached run is reused, so the count is exact.
        whole = plan(grown, {**request, "optuna_params": {"n_trials": 5, "seed": 3}})
        assert whole["stale_cache"]["exact"] is True and whole["window_warning"] == TWO_STALE

    def test_a_budget_below_an_all_cached_space_is_an_upper_bound(self, grown):
        """Every candidate cached, 2 trials over 3: how many hits is certain, which ones is not."""
        request = body([grown.strategy], [0.1, 0.2, 0.3], sweep_mode="optuna",
                       optuna_params={"n_trials": 2, "seed": 5})
        preview = plan(grown, request)
        row = preview["strategies"][0]
        assert (row["cached"], row["cached_in_space"]) == (2, 3)
        assert preview["stale_cache"]["exact"] is False and preview["stale_cache"]["runs"] == 2
        assert preview["window_warning"].startswith("Up to 2 cached runs this sweep may reuse end on")
        started, batch = launch(grown, request)
        assert started["window_warning"] == preview["window_warning"]
        runs = grown.get("/api/runs", params={"batch_id": batch["id"]}).json()["runs"]
        assert batch["skipped_count"] == 2
        assert sum(r["window_to"] < NEW_END for r in runs) <= preview["stale_cache"]["runs"]

    @pytest.mark.parametrize("mode, settings", [("optuna", {"optuna_params": {"n_trials": 3, "seed": 1}}),
                                                ("genetic", {"genetic_params": {"population_size": 3,
                                                                                "generations": 1, "seed": 1}})])
    def test_a_space_too_large_to_enumerate_is_still_checked(self, grown, monkeypatch, mode, settings):
        """Above the preview's enumeration limit the stale runs are bounded from the stored runs."""
        monkeypatch.setattr(type(main.optimizer_manager), "PREVIEW_ENUMERATION_LIMIT", 2)
        request = body([grown.strategy], [0.1, 0.2, 0.3], sweep_mode=mode, **settings)
        preview = plan(grown, request)
        assert preview["strategies"][0]["cached_in_space"] is None            # not enumerated
        assert any("too large to check against the cache" in w for w in preview["warnings"])
        assert preview["stale_cache"] == {"runs": 2, "exact": False, "window_to_min": OLD_END,
                                          "window_to_max": OLD_END, "latest_window_to": NEW_END,
                                          "unknown_window_runs": 0}
        assert preview["window_warning"] == (
            f"Up to 2 cached runs this sweep may reuse end on {OLD_END}, before the newest platform window "
            f"ending {NEW_END}; tick Overwrite to re-run them.")
        assert preview["window_warning"] in preview["warnings"]
        started, batch = launch(grown, request)
        assert started["window_warning"] == preview["window_warning"]
        runs = grown.get("/api/runs", params={"batch_id": batch["id"]}).json()["runs"]
        assert 0 < sum(r["window_to"] < NEW_END for r in runs) <= 2               # it did reuse stale runs

    def test_the_bound_for_a_large_space_counts_only_possible_hits(self, grown, monkeypatch):
        monkeypatch.setattr(type(main.optimizer_manager), "PREVIEW_ENUMERATION_LIMIT", 2)
        request = body([grown.strategy], [0.1, 0.2, 0.3], sweep_mode="optuna",
                       optuna_params={"n_trials": 1, "seed": 1})
        # capped at the trials run
        assert plan(grown, request)["window_warning"].startswith(
            f"Up to 1 cached run this sweep may reuse ends on {OLD_END}")
        # runs of another strategy, another data source, a failed run or old metrics are never hits
        launch(grown, body([make_strategy(grown.db, strategy_id="other-orb")], [0.5]))  # keeps NEW_END newest
        seed(grown.db, "other-old", raw=live_payload())                    # strategy "strat"
        seed(grown.db, "mock-old", raw=live_payload(), data_source="mock")
        grown.db.save_backtest_run(batch_id=None, param_hash="failed-old", strategy_id="sweep-orb", params={},
                                   starlark_code="#", status="failed", metrics=None, raw_response=None,
                                   error_message="no", data_source="live")
        grown.db.conn.execute("UPDATE backtest_runs SET metrics_version = 0, window_to = ? WHERE strategy_id ="
                              " 'sweep-orb' AND window_to = ?", (OLD_END, NEW_END))
        grown.db.conn.commit()
        summary = plan(grown, {**request, "optuna_params": {"n_trials": 3, "seed": 1}})["stale_cache"]
        assert summary["latest_window_to"] == NEW_END
        assert (summary["runs"], summary["unknown_window_runs"], summary["exact"]) == (2, 0, False)
        # with overwrite nothing is reused, so nothing is stale
        overwrite = plan(grown, {**request, "overwrite_existing": True})
        assert overwrite["stale_cache"] is None and overwrite["window_warning"] is None

    def test_mock_sweeps_store_the_mock_window(self, api, monkeypatch):
        monkeypatch.setattr(main.optimizer_manager, "_generate_code", fake_generate)
        strategy = make_strategy(api.db)
        assert type(main.app.state.api_client).__name__ == "MockDteSpxClient"
        _, batch = launch(api, body([strategy], [0.1, 0.2]))
        assert batch["status"] == "completed" and batch["data_source"] == "mock"
        runs = api.get("/api/runs", params={"batch_id": batch["id"]}).json()["runs"]
        expected = backtest_window(MockDteSpxClient.synthetic_snapshot("x", "h"))
        assert len(runs) == 2 and all({c: r[c] for c in WINDOW_COLUMNS} == expected for r in runs)
        assert all(r["data_source"] == "mock" for r in runs)
        latest = api.get("/api/runs/latest-window").json()
        assert latest["data_source"] == "mock" and latest["window_to"] == expected["window_to"]
        assert batch["window"]["windows_differ"] is False and batch["window"]["runs_with_window"] == 2


class TestWarningText:
    def test_dates_that_differ_are_given_as_a_range(self):
        summary = stale_cache_summary({1: "2026-12-10", 2: "2026-12-18", 3: NEW_END}, {}, NEW_END)
        assert summary == {"runs": 2, "exact": True, "window_to_min": "2026-12-10", "window_to_max": "2026-12-18",
                           "latest_window_to": NEW_END, "unknown_window_runs": 0}
        assert stale_cache_warning(summary) == (
            f"2 cached runs end between 2026-12-10 and 2026-12-18, before the newest platform window ending "
            f"{NEW_END}; tick Overwrite to re-run them.")

    def test_nothing_to_say(self):
        assert stale_cache_summary({1: OLD_END}, {}, None) is None          # no newest window known
        assert stale_cache_summary({1: NEW_END}, {2: NEW_END}, NEW_END) is None
        assert stale_cache_summary({}, {}, NEW_END) is None
        assert stale_cache_warning(None) is None

    def test_counted_bounds_make_an_upper_bound(self):
        bound = {"runs": 3, "unknown_window_runs": 1, "window_to_min": "2026-12-01", "window_to_max": OLD_END}
        summary = stale_cache_summary({1: "2026-12-10"}, {}, NEW_END, [bound])
        assert summary == {"runs": 4, "exact": False, "window_to_min": "2026-12-01", "window_to_max": OLD_END,
                           "latest_window_to": NEW_END, "unknown_window_runs": 1}
        assert stale_cache_warning(summary) == (
            f"Up to 4 cached runs this sweep may reuse end between 2026-12-01 and {OLD_END}, before the newest "
            f"platform window ending {NEW_END}; tick Overwrite to re-run them. Up to 1 cached run this sweep may "
            f"reuse has no recorded backtest window and may end before {NEW_END}; tick Overwrite to re-run it.")
        empty = {"runs": 0, "unknown_window_runs": 0, "window_to_min": None, "window_to_max": None}
        assert stale_cache_summary({}, {}, NEW_END, [empty]) is None
        assert stale_cache_summary({1: OLD_END}, {}, NEW_END, [empty])["exact"] is True

    def test_runs_before_window(self, api):
        db = api.db
        seed(db, "old", raw=live_payload())
        seed(db, "new", raw=live_payload(NEW_SESSIONS))
        seed(db, "none", raw=None)
        seed(db, "failed", raw=live_payload(), status="failed")
        seed(db, "mock", raw=live_payload(), data_source="mock")
        assert db.runs_before_window(NEW_END, "live") == {
            "runs": 1, "window_to_min": OLD_END, "window_to_max": OLD_END, "unknown_window_runs": 1}
        assert db.runs_before_window(NEW_END, "live", strategy_id="other")["runs"] == 0
        assert db.runs_before_window(NEW_END, "live", min_metrics_version=METRICS_VERSION + 1) == {
            "runs": 0, "window_to_min": None, "window_to_max": None, "unknown_window_runs": 0}
        assert db.runs_before_window(NEW_END, "mock")["runs"] == 1

    def test_a_run_counted_once_and_sure_wins_over_maybe(self):
        summary = stale_cache_summary({1: OLD_END}, {1: OLD_END, 2: None}, NEW_END)
        assert (summary["runs"], summary["unknown_window_runs"], summary["exact"]) == (1, 1, False)
        assert stale_cache_warning(summary).startswith("Up to 1 cached run this sweep may reuse ends on")
