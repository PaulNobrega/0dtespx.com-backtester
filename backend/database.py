"""SQLite database with WAL mode, migrations, and CRUD operations."""

from __future__ import annotations

import json
import logging
import sqlite3
import time
import zlib
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional

from .config import get_settings
from .metrics import WINDOW_COLUMNS, backtest_window, mar_ratio_from, normalise_window

logger = logging.getLogger(__name__)

#: "Argument not given" marker (None is a meaningful value for some columns).
_UNSET: Any = object()


class Database:
    """Thread-safe SQLite database with WAL mode."""

    _instance: Optional["Database"] = None

    def __init__(self, db_path: Optional[Path] = None):
        settings = get_settings()
        self.db_path = db_path or settings.database_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn: Optional[sqlite3.Connection] = None
        self._initialized = False

    @property
    def conn(self) -> sqlite3.Connection:
        """Get or create database connection."""
        if self._conn is None:
            self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
        return self._conn

    def initialize(self) -> None:
        """Run migrations to create/update schema."""
        if self._initialized:
            return

        cursor = self.conn.cursor()

        # Strategies table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS strategies (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                strategy_id TEXT NOT NULL,
                signal_type TEXT NOT NULL,
                signal_config_json TEXT NOT NULL,
                starlark_code TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)

        # Sweep batches table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS sweep_batches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                strategy_ids_json TEXT NOT NULL,
                sweep_mode TEXT NOT NULL,
                objective_metric TEXT,
                objective_direction TEXT,
                budget_pct REAL,
                overwrite_existing INTEGER DEFAULT 0,
                concurrency INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'queued',
                total_combinations INTEGER NOT NULL,
                completed_count INTEGER DEFAULT 0,
                skipped_count INTEGER DEFAULT 0,
                failed_count INTEGER DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                started_at TEXT,
                completed_at TEXT,
                error_message TEXT,
                grid_params_json TEXT
            )
        """)

        # Backtest runs table. One row per parameter set (param_hash); see
        # save_backtest_run for the overwrite rules.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS backtest_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                batch_id INTEGER,
                param_hash TEXT NOT NULL UNIQUE,
                strategy_id TEXT NOT NULL,
                params_json TEXT NOT NULL,
                starlark_code TEXT,
                raw_preview_response_json TEXT,
                status TEXT NOT NULL,
                error_message TEXT,
                created_at TEXT NOT NULL,

                -- Core P&L metrics (USD)
                total_pnl DECIMAL,
                net_pnl DECIMAL,
                gross_pnl DECIMAL,
                total_commissions DECIMAL,
                avg_trade_pnl DECIMAL,
                largest_win DECIMAL,
                largest_loss DECIMAL,

                -- Win/loss statistics (stats_basis: trade | session)
                trade_count INTEGER,
                winning_trades INTEGER,
                losing_trades INTEGER,
                win_rate REAL,
                profit_factor REAL,
                expectancy REAL,

                -- Risk metrics (max_drawdown: USD magnitude; *_pct: 0-100)
                max_drawdown DECIMAL,
                max_drawdown_pct REAL,
                sharpe_ratio REAL,
                sortino_ratio REAL,
                calmar_ratio REAL,
                mar_ratio REAL,
                volatility REAL,
                cagr_pct REAL,

                -- Trade distribution
                avg_holding_time_minutes REAL,
                avg_winning_trade DECIMAL,
                avg_losing_trade DECIMAL,

                -- Seasonality
                seasonality_hourly_json TEXT,
                seasonality_daily_json TEXT,
                seasonality_weekday_json TEXT,

                -- Per-session equity series (see backend.models.EquityPoint)
                equity_curve_json TEXT,

                -- Additional metrics
                consecutive_wins INTEGER,
                consecutive_losses INTEGER,
                largest_trade_pct REAL,

                FOREIGN KEY (batch_id) REFERENCES sweep_batches(id)
            )
        """)

        # Batch membership: every run a batch evaluated, including results
        # served from cache. backtest_runs.batch_id is the batch that produced
        # the stored result.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS batch_runs (
                batch_id INTEGER NOT NULL,
                run_id INTEGER NOT NULL,
                cached INTEGER NOT NULL DEFAULT 0,
                trial_number INTEGER,
                generation INTEGER,
                objective_values_json TEXT,
                created_at TEXT NOT NULL,
                PRIMARY KEY (batch_id, run_id)
            )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_batch_runs_run ON batch_runs(run_id)")

        # Create indexes
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_param_hash ON backtest_runs(param_hash)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_batch_id ON backtest_runs(batch_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_status ON backtest_runs(status)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_strategy_id ON backtest_runs(strategy_id)")

        # Lightweight migration: add columns introduced after the table was
        # first created (CREATE TABLE IF NOT EXISTS won't alter an existing db).
        self._migrate_add_columns({
            "backtest_runs": [
                ("cagr_pct", "REAL"),
                ("data_source", "TEXT"),
                ("equity_curve_json", "TEXT"),
                ("updated_at", "TEXT"),
                ("last_attempt_at", "TEXT"),
                ("attempts", "INTEGER"),
                ("last_error", "TEXT"),
                ("source_hash", "TEXT"),
                ("metrics_version", "INTEGER"),
                ("warnings_json", "TEXT"),
                ("stats_basis", "TEXT"),
                ("breakeven_trades", "INTEGER"),
                ("fills_count", "INTEGER"),
                ("session_count", "INTEGER"),
                ("starting_capital", "DECIMAL"),
                ("final_equity", "DECIMAL"),
                ("total_return_pct", "REAL"),
                ("best_day", "DECIMAL"),
                ("worst_day", "DECIMAL"),
                ("recovery_factor", "REAL"),
                ("mar_ratio", "REAL"),
                ("code_fingerprint", "TEXT"),
                ("raw_preview_response_z", "BLOB"),
                # Backtest window (backend.metrics.WINDOW_COLUMNS), read from
                # the raw payload when a run completes. window_scanned is the
                # backfill's bookkeeping: the row's updated_at ('' when null)
                # when its window columns were last written (see
                # _backfill_windows).
                ("window_from", "TEXT"),
                ("window_to", "TEXT"),
                ("window_label", "TEXT"),
                ("window_sessions", "INTEGER"),
                ("slippage_setting", "TEXT"),
                ("window_scanned", "TEXT"),
                # Entry timing window & scan interval metadata (backward compatible)
                ("entry_mode", "TEXT"),
                ("entry_window_start", "TEXT"),
                ("entry_window_end", "TEXT"),
                ("entry_window_minutes", "INTEGER"),
                ("scan_interval_minutes", "INTEGER"),
                ("condition_policy", "TEXT"),
            ],
            "sweep_batches": [
                ("grid_params_json", "TEXT"),
                ("data_source", "TEXT"),
                ("objectives_json", "TEXT"),
                ("best_run_id", "INTEGER"),
                ("best_score", "REAL"),
                ("pareto_size", "INTEGER"),
                ("paused_at", "TEXT"),
                ("paused_seconds", "REAL"),
                ("request_json", "TEXT"),
                ("owner_token", "TEXT"),
                ("heartbeat_at", "REAL"),
                ("entry_window_config_json", "TEXT"),
                # Why an interrupted sweep stopped, so the queue can offer to
                # resume it ("shutdown" | "orphan") instead of only a restart
                # that starts the search from scratch; when it happened.
                ("interrupt_reason", "TEXT"),
                ("interrupt_at", "TEXT"),
            ],
            # Definition provenance (ENTRY-9): JSON source, JSON list of
            # unsupported settings, free-text notes.
            "strategies": [
                ("source_json", "TEXT"),
                ("unsupported_json", "TEXT"),
                ("notes", "TEXT"),
            ],
        })

        # Runs stored before batch membership existed belong to the batch that
        # produced them; without this an overwrite re-run would move them out.
        cursor.execute("""
            INSERT OR IGNORE INTO batch_runs (batch_id, run_id, cached, created_at)
            SELECT batch_id, id, 0, created_at FROM backtest_runs
            WHERE batch_id IS NOT NULL AND batch_id IN (SELECT id FROM sweep_batches)
        """)

        # Drawdowns are stored as magnitudes (>= 0); older rows kept negative
        # dollars. Flipping the sign is lossless and idempotent.
        cursor.execute("UPDATE backtest_runs SET max_drawdown = -max_drawdown WHERE max_drawdown < 0")
        cursor.execute("UPDATE backtest_runs SET max_drawdown_pct = -max_drawdown_pct WHERE max_drawdown_pct < 0")

        self._backfill_mar_ratio(cursor)
        try:  # an optimisation only (latest window, sorting); never blocks startup
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_window_to ON backtest_runs(window_to)")
        except sqlite3.OperationalError:
            logger.exception("Could not create the window_to index; continuing without it")

        self.conn.commit()
        self._initialized = True

        # Windows of runs stored before the columns existed, from their raw
        # payloads (one-time: about 5-10 ms per live run, so a few thousand
        # runs add seconds to the first start). Never fails startup: a
        # problem is logged and the rows stay unscanned (retried at the next
        # start). Printed, like the other startup notes, because it runs while
        # the app is imported, before logging is configured.
        try:
            pending = self.conn.execute(
                f"SELECT COUNT(*) FROM backtest_runs WHERE {_WINDOW_PENDING}").fetchone()[0]
            if pending:
                started = time.monotonic()
                print(f"Reading the backtest window of {pending} stored run(s) from their raw payloads...")
                filled = self._backfill_windows()
                print(f"Backtest windows: {filled} of {pending} run(s) have one "
                      f"({time.monotonic() - started:.1f} s).")
        except Exception:
            logger.exception("Could not backfill backtest windows from stored payloads; continuing")
            try:
                self.conn.rollback()
            except sqlite3.Error:
                pass

    def _backfill_windows(self, batch_size: int = 100) -> int:
        """Fill the window columns of rows whose raw payload was never read, or changed since.

        ``window_scanned`` holds the row's ``updated_at`` ('' when null) as of
        the last write of its window columns (every save sets both). Candidates
        (:data:`_WINDOW_PENDING`):

        * ``window_scanned IS NULL``: stored before the columns existed, or
          inserted by an older backtester sharing the database. Existing window
          values are never cleared (only nulls are filled).
        * ``window_scanned`` differs from ``updated_at``: re-saved by an older
          backtester, which writes the new result and ``updated_at`` but not
          the window columns, so they still describe the previous result. They
          are replaced by the new payload's window (null when it has none).
          A version too old to record ``updated_at`` cannot be detected.

        Completed rows with a stored payload get :func:`backend.metrics.backtest_window`
        (other rows: no window); every candidate then gets its marker, so
        later starts skip it (idempotent). A payload that is unreadable gives
        no window. Commits per batch; returns the number of rows that got at
        least one window value.
        """
        filled = 0
        last_id = 0
        fill = ", ".join(f"{c} = COALESCE(?, {c})" for c in WINDOW_COLUMNS)
        replace = ", ".join(f"{c} = ?" for c in WINDOW_COLUMNS)
        while True:
            rows = self.conn.execute(
                "SELECT id, status, raw_preview_response_json, raw_preview_response_z, updated_at, window_scanned "
                f"FROM backtest_runs WHERE id > ? AND ({_WINDOW_PENDING}) ORDER BY id ASC LIMIT ?",
                (last_id, batch_size),
            ).fetchall()
            if not rows:
                return filled
            first_scans, rescans = [], []
            for record in rows:
                row = dict(record)
                window = dict.fromkeys(WINDOW_COLUMNS)
                if row.get("status") == "completed" and has_raw_payload(row):
                    try:
                        window = backtest_window(raw_payload(row))
                    except Exception as exc:  # one bad payload must not stop the rest
                        logger.warning("Run %s: no backtest window from its stored payload: %s", row["id"], exc)
                if any(v is not None for v in window.values()):
                    filled += 1
                marker = row.get("updated_at") or ""
                update = (*(window[c] for c in WINDOW_COLUMNS), marker, row["id"], row.get("window_scanned"))
                (first_scans if row.get("window_scanned") is None else rescans).append(update)
            # "window_scanned IS ?" re-checks the marker read above, so a row
            # saved meanwhile (by this or another process) is left alone.
            for assignments, updates in ((fill, first_scans), (replace, rescans)):
                if updates:
                    self.conn.executemany(
                        f"UPDATE backtest_runs SET {assignments}, window_scanned = ? "
                        "WHERE id = ? AND window_scanned IS ?",
                        updates,
                    )
            self.conn.commit()
            last_id = rows[-1]["id"]

    def _backfill_mar_ratio(self, cursor: sqlite3.Cursor, batch_size: int = 500) -> int:
        """Fill ``mar_ratio`` for rows stored before the column existed.

        MAR is derived only from the stored ``cagr_pct`` and ``max_drawdown_pct``
        (:func:`backend.metrics.mar_ratio_from`, the same rule every save uses),
        so old rows get it without a platform re-run and without a
        ``METRICS_VERSION`` bump. Idempotent: only rows whose MAR is missing
        while both inputs are present and the drawdown is non-zero are
        candidates, and a filled row is never selected again. Returns the
        number of rows filled.
        """
        filled = 0
        last_id = 0
        while True:
            rows = cursor.execute(
                "SELECT id, cagr_pct, max_drawdown_pct FROM backtest_runs "
                "WHERE id > ? AND mar_ratio IS NULL AND cagr_pct IS NOT NULL "
                "AND max_drawdown_pct IS NOT NULL AND max_drawdown_pct != 0 "
                "ORDER BY id ASC LIMIT ?",
                (last_id, batch_size),
            ).fetchall()
            if not rows:
                return filled
            updates = []
            for row in rows:
                value = mar_ratio_from(row["cagr_pct"], row["max_drawdown_pct"])
                if value is not None:
                    updates.append((value, row["id"]))
            if updates:
                cursor.executemany("UPDATE backtest_runs SET mar_ratio = ? WHERE id = ?", updates)
                filled += len(updates)
            last_id = rows[-1]["id"]

    def _migrate_add_columns(self, spec: dict[str, list[tuple[str, str]]]) -> None:
        """Add any missing columns to existing tables.

        Args:
            spec: table name -> list of (column_name, SQL type) to ensure exist.
        """
        cursor = self.conn.cursor()
        for table, columns in spec.items():
            try:
                existing = {row[1] for row in cursor.execute(f"PRAGMA table_info({table})")}
            except sqlite3.DatabaseError:
                continue
            for name, sql_type in columns:
                if name in existing:
                    continue
                try:
                    cursor.execute(f"ALTER TABLE {table} ADD COLUMN {name} {sql_type}")
                except sqlite3.OperationalError:
                    # Column appeared concurrently; harmless.
                    pass

    def close(self) -> None:
        """Close database connection."""
        if self._conn:
            self._conn.close()
            self._conn = None

    # Strategy CRUD

    def save_strategy(
        self,
        strategy_id: str,
        name: str,
        signal_type: str,
        signal_config: dict[str, Any],
        starlark_code: str,
        source: Any = None,
        unsupported: Optional[list[str]] = None,
        notes: Optional[str] = None,
    ) -> str:
        """Save or update a strategy. Returns strategy UUID.

        ``strategy_id`` is the trader-facing identity, so rebuilding an existing
        strategy must update its row (preserving the UUID that sweep history and
        runs reference) instead of inserting a second row. Only a genuinely new
        ``strategy_id`` allocates a fresh UUID. ``source`` / ``unsupported`` /
        ``notes`` replace the stored provenance (``None`` clears it).
        """
        return self.save_strategies([{
            "strategy_id": strategy_id,
            "name": name,
            "signal_type": signal_type,
            "signal_config": signal_config,
            "starlark_code": starlark_code,
            "source": source,
            "unsupported": unsupported,
            "notes": notes,
        }])[0][0]

    def save_strategies(self, rows: list[dict[str, Any]]) -> list[tuple[str, bool]]:
        """Upsert several strategies in one transaction (all or nothing).

        Each row has the keyword arguments of :meth:`save_strategy`. Returns
        ``(uuid, created)`` per row, in order; a row repeating an earlier
        row's ``strategy_id`` updates it (the last copy wins). On any error
        nothing is stored.
        """
        import uuid

        now = datetime.now(timezone.utc).isoformat()
        cursor = self.conn.cursor()
        out: list[tuple[str, bool]] = []
        try:
            for row in rows:
                values = (
                    row["name"],
                    row["signal_type"],
                    json.dumps(row["signal_config"]),
                    row["starlark_code"],
                    _optional_json(row.get("source")),
                    _optional_json(row.get("unsupported")),
                    row.get("notes"),
                )
                cursor.execute("SELECT id FROM strategies WHERE strategy_id = ?", (row["strategy_id"],))
                existing = cursor.fetchone()
                if existing:
                    strategy_uuid = existing["id"]
                    cursor.execute(
                        """
                        UPDATE strategies
                        SET name = ?, signal_type = ?, signal_config_json = ?, starlark_code = ?,
                            source_json = ?, unsupported_json = ?, notes = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (*values, now, strategy_uuid),
                    )
                    out.append((strategy_uuid, False))
                else:
                    strategy_uuid = str(uuid.uuid4())
                    cursor.execute(
                        """
                        INSERT INTO strategies
                        (id, strategy_id, name, signal_type, signal_config_json, starlark_code,
                         source_json, unsupported_json, notes, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (strategy_uuid, row["strategy_id"], *values, now, now),
                    )
                    out.append((strategy_uuid, True))
            self.conn.commit()
        except BaseException:
            self.conn.rollback()
            raise
        return out

    def get_strategy(self, strategy_uuid: str) -> Optional[dict[str, Any]]:
        """Get a strategy by UUID."""
        cursor = self.conn.cursor()
        cursor.execute("SELECT * FROM strategies WHERE id = ?", (strategy_uuid,))
        row = cursor.fetchone()
        if row:
            return dict(row)
        return None

    def find_strategy_by_strategy_id(self, strategy_id: str, case_insensitive: bool = False) -> Optional[dict[str, Any]]:
        """The strategy with this ``strategy_id`` (optionally ignoring case), else None."""
        cursor = self.conn.cursor()
        if case_insensitive:
            cursor.execute(
                "SELECT * FROM strategies WHERE lower(strategy_id) = lower(?) ORDER BY strategy_id = ? DESC LIMIT 1",
                (strategy_id, strategy_id),
            )
        else:
            cursor.execute("SELECT * FROM strategies WHERE strategy_id = ?", (strategy_id,))
        row = cursor.fetchone()
        return dict(row) if row else None

    def update_strategy(
        self,
        strategy_uuid: str,
        name: str,
        signal_config: dict[str, Any],
        starlark_code: str,
        **metadata: Any,
    ) -> bool:
        """Update a strategy's name, config and code. Returns True if updated.

        ``metadata`` may hold ``source``, ``unsupported`` and ``notes``; only
        the keys given are changed (``None`` clears one).
        """
        now = datetime.now(timezone.utc).isoformat()
        sets = ["name = ?", "signal_config_json = ?", "starlark_code = ?", "updated_at = ?"]
        values: list[Any] = [name, json.dumps(signal_config), starlark_code, now]
        for key, column in (("source", "source_json"), ("unsupported", "unsupported_json"), ("notes", "notes")):
            if key in metadata:
                sets.append(f"{column} = ?")
                value = metadata[key]
                values.append(value if key == "notes" else _optional_json(value))
        unknown = set(metadata) - {"source", "unsupported", "notes"}
        if unknown:
            raise TypeError(f"unknown strategy metadata: {', '.join(sorted(unknown))}")
        cursor = self.conn.cursor()
        cursor.execute(f"UPDATE strategies SET {', '.join(sets)} WHERE id = ?", (*values, strategy_uuid))
        self.conn.commit()
        return cursor.rowcount > 0

    def replace_strategy_code(self, strategy_uuid: str, expected_code: str, starlark_code: str) -> bool:
        """Replace a strategy's stored Starlark only while it is still ``expected_code``.

        Used after a market data refresh (the definition is unchanged, so
        ``updated_at`` is kept). A save in between wins: returns False.
        """
        cursor = self.conn.cursor()
        cursor.execute("UPDATE strategies SET starlark_code = ? WHERE id = ? AND starlark_code = ?",
                       (starlark_code, strategy_uuid, expected_code))
        self.conn.commit()
        return cursor.rowcount > 0

    def list_strategies(self) -> list[dict[str, Any]]:
        """List all strategies."""
        cursor = self.conn.cursor()
        cursor.execute("SELECT * FROM strategies ORDER BY created_at DESC")
        return [dict(row) for row in cursor.fetchall()]

    def delete_strategy(self, strategy_uuid: str) -> bool:
        """Delete a strategy. Returns True if deleted."""
        cursor = self.conn.cursor()
        cursor.execute("DELETE FROM strategies WHERE id = ?", (strategy_uuid,))
        self.conn.commit()
        return cursor.rowcount > 0

    def delete_all_strategies(self) -> int:
        """Delete every saved strategy. Returns the number deleted."""
        cursor = self.conn.cursor()
        cursor.execute("DELETE FROM strategies")
        self.conn.commit()
        return cursor.rowcount

    # Sweep batch CRUD

    def create_sweep_batch(
        self,
        name: str,
        strategy_ids: list[str],
        sweep_mode: str,
        objective_metric: Optional[str],
        objective_direction: Optional[str],
        budget_pct: Optional[float],
        overwrite_existing: bool,
        concurrency: int,
        total_combinations: int,
        grid_params: Optional[dict[str, Any]] = None,
        data_source: Optional[str] = None,
        objectives: Optional[list[dict[str, str]]] = None,
        request: Optional[dict[str, Any]] = None,
        entry_window_config: Optional[dict[str, Any]] = None,
    ) -> int:
        """Create a new sweep batch. Returns batch ID.

        ``objectives`` defaults to ``[{objective_metric, objective_direction}]``;
        ``request`` is the resolved sweep specification (seeds, budgets, plan).
        """
        now = datetime.now(timezone.utc).isoformat()
        if objectives is None and objective_metric and objective_direction:
            objectives = [{"metric": objective_metric, "direction": objective_direction}]
        if entry_window_config is None and grid_params:
            _win_keys = ("ENTRY_MODE", "ENTRY_TIME_START", "ENTRY_TIME_END",
                         "ENTRY_WINDOW_MINUTES", "SCAN_INTERVAL_MINUTES", "CONDITION_POLICY")
            found = {k: grid_params[k] for k in _win_keys if k in grid_params}
            if found:
                entry_window_config = found

        cursor = self.conn.cursor()
        cursor.execute(
            """
            INSERT INTO sweep_batches
            (name, strategy_ids_json, sweep_mode, objective_metric, objective_direction,
             budget_pct, overwrite_existing, concurrency, status, total_combinations, created_at, updated_at,
             grid_params_json, data_source, objectives_json, request_json, entry_window_config_json, paused_seconds)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?, 0)
            """,
            (
                name,
                json.dumps(strategy_ids),
                sweep_mode,
                objective_metric,
                objective_direction,
                budget_pct,
                1 if overwrite_existing else 0,
                concurrency,
                total_combinations,
                now,
                now,
                json.dumps(grid_params) if grid_params else None,
                data_source,
                json.dumps(objectives) if objectives else None,
                _json_text(request) if request is not None else None,
                _json_text(entry_window_config) if entry_window_config is not None else None,
            ),
        )
        self.conn.commit()
        return cursor.lastrowid

    def set_batch_data_source(self, batch_id: int, data_source: str) -> None:
        """Record whether a batch ran against the platform (live) or the mock."""
        self.conn.execute(
            "UPDATE sweep_batches SET data_source = ? WHERE id = ?", (data_source, batch_id)
        )
        self.conn.commit()

    def update_sweep_batch_status(
        self,
        batch_id: int,
        status: str,
        error_message: Any = _UNSET,
        interrupt_reason: Any = _UNSET,
        interrupt_at: Any = _UNSET,
    ) -> None:
        """Set a batch's status and the timestamps that go with it.

        * ``started_at`` is set the first time the batch runs (a resume keeps it).
        * ``paused`` records ``paused_at``; leaving the pause (resume or a
          terminal status) adds the paused time to ``paused_seconds``, so rates
          and ETAs measure active time only.
        * Terminal statuses (completed/failed/cancelled) set ``completed_at``.
        * ``error_message`` is only written when passed: cancelling a failed
          or interrupted batch keeps the reason it failed.
        * ``interrupt_reason``/``interrupt_at`` record why an interrupted sweep
          stopped (so the queue can offer to resume it); passing it as None
          clears the flag again, which every run that is not an interruption
          does.
        """
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        row = self.conn.execute(
            "SELECT paused_at, paused_seconds FROM sweep_batches WHERE id = ?", (batch_id,)
        ).fetchone()
        if row is None:
            return
        sets = ["status = ?", "updated_at = ?"]
        values: list[Any] = [status, now]
        if status == "running":
            sets.append("started_at = COALESCE(started_at, ?)")
            values.append(now)
        if interrupt_reason is _UNSET:
            # No reason given: the batch runs, pauses, or ends by a choice of
            # its user, so it is not one the queue should offer to resume.
            interrupt_reason = None
        sets.append("interrupt_reason = ?")
        values.append(interrupt_reason)
        if interrupt_at is not _UNSET:
            sets.append("interrupt_at = ?")
            values.append(interrupt_at)
        if status == "paused":
            sets.append("paused_at = COALESCE(paused_at, ?)")
            values.append(now)
        elif row["paused_at"]:
            try:
                paused = (now_dt - datetime.fromisoformat(row["paused_at"])).total_seconds()
            except (TypeError, ValueError):
                paused = 0.0
            sets.append("paused_seconds = ?")
            values.append((row["paused_seconds"] or 0.0) + max(0.0, paused))
            sets.append("paused_at = NULL")
        if status in ("completed", "failed", "cancelled"):
            sets.append("completed_at = ?")
            values.append(now)
        if error_message is not _UNSET:
            sets.append("error_message = ?")
            values.append(error_message)
        values.append(batch_id)
        self.conn.execute(f"UPDATE sweep_batches SET {', '.join(sets)} WHERE id = ?", values)
        self.conn.commit()

    def restore_sweep_started_at(self, batch_id: int, started_at: str) -> None:
        """Put a resumed sweep's original ``started_at`` back.

        A run that continues a stopped sweep is not its first start, so the
        elapsed time and rate of the whole sweep stay on one basis. Only the
        start time is touched: ``completed_at`` keeps its new value and
        ``paused_at``/``paused_seconds`` are untouched.
        """
        self.conn.execute("UPDATE sweep_batches SET started_at = ? WHERE id = ?", (started_at, batch_id))
        self.conn.commit()

    def mark_batch_interrupt(self, batch_id: int, reason: str) -> None:
        """Record that a server stop interrupted ``batch_id`` (see ``interrupt_reason``).

        Only written for a batch that does not already carry a reason, so the
        first stop of a restarted sweep is the one kept.
        """
        self.conn.execute(
            "UPDATE sweep_batches SET interrupt_reason = ?, interrupt_at = ?"
            " WHERE id = ? AND interrupt_reason IS NULL",
            (reason, datetime.now(timezone.utc).isoformat(), batch_id),
        )
        self.conn.commit()

    def clear_batch_interrupt(self, batch_id: int) -> None:
        """Forget that the batch was interrupted by a server stop.

        The batch runs again by choice (the sweep was resumed), so its card is
        no longer offered as "resume this interrupted sweep".
        """
        self.conn.execute(
            "UPDATE sweep_batches SET interrupt_reason = NULL, interrupt_at = NULL WHERE id = ?", (batch_id,)
        )
        self.conn.commit()

    def list_interrupted_batches(self, limit: Optional[int] = 50) -> list[dict[str, Any]]:
        """Batches left cancelled by a server stop, newest first.

        Only they carry an ``interrupt_reason``; a sweep cancelled by its user
        has none, so it is not offered for a resume.
        """
        query = "SELECT * FROM sweep_batches WHERE interrupt_reason IS NOT NULL ORDER BY interrupt_at DESC, id DESC"
        if limit is not None:
            query += " LIMIT ?"
        params: list[Any] = [] if limit is None else [limit]
        cursor = self.conn.execute(query, params)
        return [dict(row) for row in cursor.fetchall()]

    def set_batch_summary(self, batch_id: int, **fields: Any) -> None:
        """Update best_run_id / best_score / pareto_size (only the ones given)."""
        allowed = ("best_run_id", "best_score", "pareto_size")
        updates = {k: fields[k] for k in allowed if k in fields}
        if not updates:
            return
        assignments = ", ".join(f"{name} = ?" for name in updates)
        self.conn.execute(
            f"UPDATE sweep_batches SET {assignments} WHERE id = ?", [*updates.values(), batch_id]
        )
        self.conn.commit()

    def update_batch_counts(
        self,
        batch_id: int,
        completed: Optional[int] = None,
        skipped: Optional[int] = None,
        failed: Optional[int] = None,
    ) -> None:
        """Increment batch progress counts (additive)."""
        updates = ["updated_at = ?"]
        params: list[Any] = [datetime.now(timezone.utc).isoformat()]

        if completed is not None:
            updates.append("completed_count = completed_count + ?")
            params.append(completed)
        if skipped is not None:
            updates.append("skipped_count = skipped_count + ?")
            params.append(skipped)
        if failed is not None:
            updates.append("failed_count = failed_count + ?")
            params.append(failed)

        params.append(batch_id)
        cursor = self.conn.cursor()
        cursor.execute(f"UPDATE sweep_batches SET {', '.join(updates)} WHERE id = ?", params)
        self.conn.commit()

    def set_batch_progress(
        self,
        batch_id: int,
        total: Optional[int] = None,
        completed: Optional[int] = None,
        skipped: Optional[int] = None,
        failed: Optional[int] = None,
    ) -> None:
        """Set batch progress counts (absolute, not additive)."""
        updates = ["updated_at = ?"]
        params: list[Any] = [datetime.now(timezone.utc).isoformat()]

        if total is not None:
            updates.append("total_combinations = ?")
            params.append(total)
        if completed is not None:
            updates.append("completed_count = ?")
            params.append(completed)
        if skipped is not None:
            updates.append("skipped_count = ?")
            params.append(skipped)
        if failed is not None:
            updates.append("failed_count = ?")
            params.append(failed)

        params.append(batch_id)
        cursor = self.conn.cursor()
        cursor.execute(f"UPDATE sweep_batches SET {', '.join(updates)} WHERE id = ?", params)
        self.conn.commit()

    def get_sweep_batch(self, batch_id: int) -> Optional[dict[str, Any]]:
        """Get a sweep batch by ID."""
        cursor = self.conn.cursor()
        cursor.execute("SELECT * FROM sweep_batches WHERE id = ?", (batch_id,))
        row = cursor.fetchone()
        if row:
            return dict(row)
        return None

    def claim_sweep_batch(self, batch_id: int, owner_token: str, now: Optional[float] = None) -> None:
        """Record which server process runs a batch (and its first heartbeat).

        ``heartbeat_at`` is wall-clock epoch seconds; another process sharing
        the database only treats the batch as orphaned once it goes stale.
        """
        self.conn.execute(
            "UPDATE sweep_batches SET owner_token = ?, heartbeat_at = ? WHERE id = ?",
            (owner_token, time.time() if now is None else now, batch_id),
        )
        self.conn.commit()

    def heartbeat_sweep_batches(
        self, owner_token: str, batch_ids: list[int], now: Optional[float] = None
    ) -> dict[int, str]:
        """Refresh the heartbeat of the owner's batches; returns ``{id: status}``.

        Ids missing from the result were deleted. A batch another process has
        re-claimed is not touched.
        """
        ids = [int(i) for i in batch_ids]
        if not ids:
            return {}
        marks = ", ".join("?" * len(ids))
        self.conn.execute(
            f"UPDATE sweep_batches SET heartbeat_at = ? WHERE owner_token = ? AND id IN ({marks})",
            [time.time() if now is None else now, owner_token, *ids],
        )
        self.conn.commit()
        rows = self.conn.execute(f"SELECT id, status FROM sweep_batches WHERE id IN ({marks})", ids)
        return {row["id"]: row["status"] for row in rows.fetchall()}

    def list_sweep_batches(
        self, limit: Optional[int] = 50, statuses: Optional[tuple[str, ...] | list[str]] = None
    ) -> list[dict[str, Any]]:
        """List sweep batches, newest first (``limit=None``: all of them)."""
        where = ""
        params: list[Any] = []
        if statuses:
            where = f"WHERE status IN ({', '.join('?' * len(statuses))})"
            params.extend(statuses)
        query = f"SELECT * FROM sweep_batches {where} ORDER BY created_at DESC, id DESC"
        if limit is not None:
            query += " LIMIT ?"
            params.append(limit)
        cursor = self.conn.cursor()
        cursor.execute(query, params)
        return [dict(row) for row in cursor.fetchall()]

    def count_sweep_batches(self, statuses: tuple[str, ...] | list[str]) -> int:
        cursor = self.conn.execute(
            f"SELECT COUNT(*) FROM sweep_batches WHERE status IN ({', '.join('?' * len(statuses))})",
            list(statuses),
        )
        return cursor.fetchone()[0]

    def delete_sweep_batch(self, batch_id: int) -> bool:
        """Delete a sweep batch and the runs it produced. Returns True if deleted.

        Runs that another batch also used (batch membership) are kept and
        re-attributed to that batch instead of disappearing from its results.
        """
        cursor = self.conn.cursor()
        self._delete_batch_runs(cursor, batch_id)
        cursor.execute("DELETE FROM sweep_batches WHERE id = ?", (batch_id,))
        deleted = cursor.rowcount > 0
        self.conn.commit()
        return deleted

    def _delete_batch_runs(self, cursor: sqlite3.Cursor, batch_id: int) -> int:
        cursor.execute("DELETE FROM batch_runs WHERE batch_id = ?", (batch_id,))
        owned = [row[0] for row in cursor.execute(
            "SELECT id FROM backtest_runs WHERE batch_id = ?", (batch_id,)
        ).fetchall()]
        deleted = 0
        for run_id in owned:
            other = cursor.execute(
                "SELECT batch_id FROM batch_runs WHERE run_id = ? ORDER BY created_at DESC LIMIT 1",
                (run_id,),
            ).fetchone()
            if other:
                cursor.execute("UPDATE backtest_runs SET batch_id = ? WHERE id = ?", (other[0], run_id))
            else:
                cursor.execute("DELETE FROM backtest_runs WHERE id = ?", (run_id,))
                deleted += 1
        return deleted

    # Backtest run CRUD

    def get_backtest_run(self, run_id: int) -> Optional[dict[str, Any]]:
        """Get a single backtest run by ID."""
        cursor = self.conn.cursor()
        cursor.execute("SELECT * FROM backtest_runs WHERE id = ?", (run_id,))
        row = cursor.fetchone()
        if row:
            return dict(row)
        return None

    def delete_backtest_run(self, run_id: int) -> bool:
        """Delete a backtest run. Returns True if deleted."""
        cursor = self.conn.cursor()
        cursor.execute("DELETE FROM backtest_runs WHERE id = ?", (run_id,))
        deleted = cursor.rowcount > 0
        cursor.execute("DELETE FROM batch_runs WHERE run_id = ?", (run_id,))
        cursor.execute(
            "UPDATE sweep_batches SET best_run_id = NULL, best_score = NULL WHERE best_run_id = ?", (run_id,)
        )
        self.conn.commit()
        return deleted

    def get_run_batch_ids(self, run_id: int) -> list[int]:
        """Batches a run belongs to (membership or producing batch)."""
        rows = self.conn.execute(
            "SELECT batch_id FROM batch_runs WHERE run_id = ? "
            "UNION SELECT batch_id FROM backtest_runs WHERE id = ? AND batch_id IS NOT NULL",
            (run_id, run_id),
        ).fetchall()
        return sorted({row[0] for row in rows})

    def get_batch_member_runs(
        self, batch_id: int, status: Optional[str] = None, light: bool = True
    ) -> list[dict[str, Any]]:
        """Every run of a batch (membership, cached ones included), oldest first."""
        where, params = self._run_filters(batch_id=batch_id, status=status)
        columns = self._columns(light)
        cursor = self.conn.execute(
            f"SELECT {columns} FROM backtest_runs WHERE {where} ORDER BY id ASC", params
        )
        return [dict(row) for row in cursor.fetchall()]

    def _columns(self, light: bool, exclude: frozenset[str] = frozenset()) -> str:
        skip = (_HEAVY_RUN_COLUMNS if light else frozenset()) | exclude
        if not skip:
            return "*"
        names = [row[1] for row in self.conn.execute("PRAGMA table_info(backtest_runs)")]
        return ", ".join(n for n in names if n not in skip)

    def delete_runs_for_batch(self, batch_id: int) -> int:
        """Delete the runs a batch produced (runs shared with other batches stay)."""
        cursor = self.conn.cursor()
        deleted = self._delete_batch_runs(cursor, batch_id)
        self.conn.commit()
        return deleted

    def delete_all_runs(self) -> int:
        """Delete every backtest run and all batch membership rows."""
        cursor = self.conn.cursor()
        cursor.execute("DELETE FROM backtest_runs")
        deleted = cursor.rowcount
        cursor.execute("DELETE FROM batch_runs")
        cursor.execute("UPDATE sweep_batches SET best_run_id = NULL, best_score = NULL, pareto_size = NULL")
        self.conn.commit()
        return deleted

    # Batch membership

    def link_run_to_batch(
        self,
        batch_id: int,
        run_id: int,
        cached: bool = False,
        trial_number: Optional[int] = None,
        generation: Optional[int] = None,
        objective_values: Optional[Any] = None,
        commit: bool = True,
    ) -> None:
        """Record that ``batch_id`` evaluated ``run_id`` (fresh or from cache)."""
        self.conn.execute(
            """
            INSERT INTO batch_runs (batch_id, run_id, cached, trial_number, generation,
                                    objective_values_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(batch_id, run_id) DO UPDATE SET
                cached = MIN(batch_runs.cached, excluded.cached),
                trial_number = COALESCE(excluded.trial_number, batch_runs.trial_number),
                generation = COALESCE(excluded.generation, batch_runs.generation),
                objective_values_json = COALESCE(excluded.objective_values_json, batch_runs.objective_values_json)
            """,
            (
                batch_id,
                run_id,
                1 if cached else 0,
                trial_number,
                generation,
                json.dumps(objective_values) if objective_values is not None else None,
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        if commit:
            self.conn.commit()

    def get_batch_runs(self, batch_id: int) -> list[dict[str, Any]]:
        """Membership rows of a batch (run_id, cached, trial_number, ...)."""
        cursor = self.conn.execute(
            "SELECT * FROM batch_runs WHERE batch_id = ? ORDER BY created_at, run_id", (batch_id,)
        )
        return [dict(row) for row in cursor.fetchall()]

    def get_run_by_param_hash(self, param_hash: str) -> Optional[dict[str, Any]]:
        """Get a backtest run by param hash."""
        cursor = self.conn.cursor()
        cursor.execute("SELECT * FROM backtest_runs WHERE param_hash = ?", (param_hash,))
        row = cursor.fetchone()
        if row:
            return dict(row)
        return None

    def save_backtest_run(
        self,
        batch_id: Optional[int],
        param_hash: str,
        strategy_id: str,
        params: dict[str, Any],
        starlark_code: str,
        status: str,
        metrics: Optional[dict[str, Any]] = None,
        raw_response: Optional[Any] = None,
        error_message: Optional[str] = None,
        data_source: str = "live",
        source_hash: Optional[str] = None,
        created_at: Optional[str] = None,
        updated_at: Optional[str] = None,
        code_fingerprint: Optional[str] = None,
        window: Optional[dict[str, Any]] = None,
    ) -> int:
        """Save or update the run for ``param_hash``. Returns the run ID.

        The backtest window columns (:data:`backend.metrics.WINDOW_COLUMNS`)
        of a ``completed`` run come from ``raw_response``
        (:func:`backend.metrics.backtest_window`); non-null values in
        ``window`` (an import that carries them) take precedence. Other
        statuses store null windows.

        ``code_fingerprint`` identifies the generated Starlark (see
        :func:`backend.optimizers.params.code_fingerprint`); the sweep cache
        only reuses a row whose fingerprint matches the current code.

        ``metrics`` uses the column names of :data:`RUN_METRIC_COLUMNS` plus the
        JSON keys of :data:`RUN_JSON_FIELDS`; values are stored as given (no unit
        rescaling - win_rate etc. are already percentages), except ``mar_ratio``,
        which is always derived from the given ``cagr_pct`` and
        ``max_drawdown_pct`` (:func:`backend.metrics.mar_ratio_from`). ``raw_response`` is
        the platform payload, stored as compact JSON for audit (zlib-compressed
        when large, see :func:`encode_raw_payload`; read it back with
        :func:`raw_payload_text`).

        Overwrite rules for an existing row:
        * a failed attempt never replaces a completed result; it is recorded in
          ``last_error``/``attempts`` and the good metrics and code stay;
        * a mock (synthetic) result never replaces a completed live result;
        * otherwise every column is replaced, including ``starlark_code`` (so
          the detail always shows the code that produced the metrics) and
          ``updated_at``. ``created_at`` keeps the first-run time.
        Every save records batch membership when ``batch_id`` is given.
        """
        now = datetime.now(timezone.utc).isoformat()
        metrics = metrics or {}
        values: dict[str, Any] = {col: _db_value(metrics.get(col)) for col in RUN_METRIC_COLUMNS}
        # MAR is derived, never stored as given: whatever the caller passed (a
        # fresh metric set, an imported row, a test double), the column always
        # equals this row's cagr_pct / max_drawdown_pct.
        values["mar_ratio"] = _db_value(
            mar_ratio_from(metrics.get("cagr_pct"), metrics.get("max_drawdown_pct"))
        )
        for key, column in RUN_JSON_FIELDS.items():
            value = metrics.get(key)
            values[column] = _json_text(value) if value not in (None, {}, []) else None
        values["metrics_version"] = metrics.get("metrics_version") if metrics else None
        raw_json, raw_z = encode_raw_payload(raw_response)
        values.update(_window_values(status, raw_response, window))
        values.update(_entry_window_columns(params))

        cursor = self.conn.cursor()
        existing = self.get_run_by_param_hash(param_hash)
        if existing is None:
            columns = {
                "batch_id": batch_id,
                "param_hash": param_hash,
                "strategy_id": strategy_id,
                "params_json": json.dumps(params),
                "starlark_code": starlark_code,
                "status": status,
                "error_message": error_message,
                "last_error": error_message if status == "failed" else None,
                "raw_preview_response_json": raw_json,
                "raw_preview_response_z": raw_z,
                "data_source": data_source,
                "source_hash": source_hash,
                "code_fingerprint": code_fingerprint,
                "created_at": created_at or now,
                "updated_at": updated_at or created_at or now,
                "last_attempt_at": now,
                "attempts": 1,
                **values,
            }
            columns["window_scanned"] = columns["updated_at"]  # the window matches this write
            cursor.execute(
                f"INSERT INTO backtest_runs ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
                list(columns.values()),
            )
            run_id = cursor.lastrowid
        else:
            run_id = existing["id"]
            keeps_good_result = existing.get("status") == "completed" and (
                status != "completed"
                or (data_source == "mock" and (existing.get("data_source") or "live") == "live")
            )
            if keeps_good_result:
                note = error_message or "attempt failed"
                if status == "completed":
                    note = "A mock (synthetic) result was not stored over this live backtest."
                cursor.execute(
                    """
                    UPDATE backtest_runs
                    SET last_error = ?, last_attempt_at = ?, attempts = COALESCE(attempts, 1) + 1
                    WHERE id = ?
                    """,
                    (note, now, run_id),
                )
            else:
                columns = {
                    "strategy_id": strategy_id,
                    "params_json": json.dumps(params),
                    "starlark_code": starlark_code,
                    "status": status,
                    "error_message": error_message,
                    "last_error": error_message if status == "failed" else None,
                    "raw_preview_response_json": raw_json,
                    "raw_preview_response_z": raw_z,
                    "data_source": data_source,
                    "source_hash": source_hash,
                    "code_fingerprint": code_fingerprint,
                    "updated_at": updated_at or now,
                    "last_attempt_at": now,
                    **values,
                }
                columns["window_scanned"] = columns["updated_at"]  # the window matches this write
                assignments = [f"{name} = ?" for name in columns]
                params_list = list(columns.values())
                if batch_id is not None:
                    assignments.append("batch_id = ?")
                    params_list.append(batch_id)
                assignments.append("attempts = COALESCE(attempts, 1) + 1")
                params_list.append(run_id)
                cursor.execute(
                    f"UPDATE backtest_runs SET {', '.join(assignments)} WHERE id = ?",
                    params_list,
                )
            if batch_id is not None:
                self.link_run_to_batch(batch_id, run_id, cached=keeps_good_result, commit=False)
                self.conn.commit()
                return run_id

        if batch_id is not None:
            self.link_run_to_batch(batch_id, run_id, cached=False, commit=False)
        self.conn.commit()
        return run_id

    def _run_filters(
        self,
        batch_id: Optional[int] = None,
        status: Optional[str] = None,
        strategy_id: Optional[str] = None,
        run_ids: Optional[list[int]] = None,
        max_id: Optional[int] = None,
        entry_mode: Optional[str] = None,
        scan_interval_minutes: Optional[int] = None,
    ) -> tuple[str, list[Any]]:
        clauses = ["1=1"]
        params: list[Any] = []
        if max_id is not None:
            clauses.append("id <= ?")
            params.append(int(max_id))
        if batch_id is not None:
            clauses.append("(batch_id = ? OR id IN (SELECT run_id FROM batch_runs WHERE batch_id = ?))")
            params.extend([batch_id, batch_id])
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        if strategy_id is not None:
            clauses.append("strategy_id = ?")
            params.append(strategy_id)
        if entry_mode is not None:
            clauses.append("entry_mode = ?")
            params.append(entry_mode)
        if scan_interval_minutes is not None:
            clauses.append("scan_interval_minutes = ?")
            params.append(int(scan_interval_minutes))
        if run_ids is not None:
            ids = [int(i) for i in run_ids]
            if not ids:
                clauses.append("0")
            else:
                clauses.append(f"id IN ({', '.join('?' * len(ids))})")
                params.extend(ids)
        return " AND ".join(clauses), params

    @staticmethod
    def _order_clause(sort: Optional[str], order: str) -> str:
        direction = "ASC" if str(order).lower() == "asc" else "DESC"
        if sort in (None, "", "updated_at"):
            expr = "COALESCE(updated_at, created_at)"
        elif sort in RUN_SORT_FIELDS:
            expr = sort
        else:
            raise ValueError(f"Unknown sort field {sort!r}")
        # Missing values sort last in either direction.
        return f"({expr} IS NULL) ASC, {expr} {direction}, id {direction}"

    def get_backtest_runs(
        self,
        batch_id: Optional[int] = None,
        status: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
        strategy_id: Optional[str] = None,
        sort: Optional[str] = None,
        order: str = "desc",
        run_ids: Optional[list[int]] = None,
        light: bool = False,
        entry_mode: Optional[str] = None,
        scan_interval_minutes: Optional[int] = None,
    ) -> list[dict[str, Any]]:
        """Runs matching the filters. ``batch_id`` matches batch membership.

        ``light=True`` skips the heavy columns (equity curve, daily seasonality,
        raw payload, Starlark) for list views.
        """
        where, params = self._run_filters(
            batch_id, status, strategy_id, run_ids,
            entry_mode=entry_mode, scan_interval_minutes=scan_interval_minutes,
        )
        columns = self._columns(light)
        query = (
            f"SELECT {columns} FROM backtest_runs WHERE {where} "
            f"ORDER BY {self._order_clause(sort, order)} LIMIT ? OFFSET ?"
        )
        cursor = self.conn.cursor()
        cursor.execute(query, [*params, limit, offset])
        return [dict(row) for row in cursor.fetchall()]

    def iter_backtest_runs(
        self,
        batch_id: Optional[int] = None,
        run_ids: Optional[list[int]] = None,
        page_size: int = 500,
        max_id: Optional[int] = None,
        include_raw: bool = True,
    ):
        """Yield every matching run (oldest first), paging through the table.

        Only ``page_size`` rows are held at a time. ``max_id`` bounds the scan
        (an export pins it so rows a running sweep adds later are not
        included); ``include_raw=False`` does not read the raw platform payload.
        """
        exclude = frozenset() if include_raw else _RAW_COLUMNS
        last_id = 0
        while True:
            where, params = self._run_filters(batch_id=batch_id, run_ids=run_ids, max_id=max_id)
            cursor = self.conn.execute(
                f"SELECT {self._columns(False, exclude)} FROM backtest_runs "
                f"WHERE {where} AND id > ? ORDER BY id ASC LIMIT ?",
                [*params, last_id, page_size],
            )
            rows = [dict(row) for row in cursor.fetchall()]
            if not rows:
                return
            yield from rows
            last_id = rows[-1]["id"]

    def max_run_id(self) -> int:
        """Highest backtest run id (0 for an empty table)."""
        return int(self.conn.execute("SELECT COALESCE(MAX(id), 0) FROM backtest_runs").fetchone()[0])

    def compress_stored_raw_payloads(self, batch_size: int = 200) -> int:
        """Move large legacy text payloads into the compressed column.

        Rows written before compression existed keep their payload as text;
        this rewrites the large ones losslessly (idempotent) and returns how
        many rows changed. Space is reused by later writes; run ``VACUUM`` to
        shrink the file itself.
        """
        changed = 0
        last_id = 0
        while True:
            rows = self.conn.execute(
                "SELECT id, raw_preview_response_json FROM backtest_runs WHERE id > ? "
                "AND raw_preview_response_z IS NULL AND length(raw_preview_response_json) >= ? "
                "ORDER BY id ASC LIMIT ?",
                (last_id, RAW_COMPRESS_MIN_BYTES, batch_size),
            ).fetchall()
            if not rows:
                return changed
            for row in rows:
                text = row["raw_preview_response_json"]
                data = text.encode("utf-8") if isinstance(text, str) else bytes(text)
                self.conn.execute(
                    "UPDATE backtest_runs SET raw_preview_response_z = ?, raw_preview_response_json = NULL "
                    "WHERE id = ?",
                    (zlib.compress(data, RAW_COMPRESS_LEVEL), row["id"]),
                )
                changed += 1
            self.conn.commit()
            last_id = rows[-1]["id"]

    # Backtest windows

    def latest_window(self, data_source: Optional[str] = "live") -> dict[str, Any]:
        """The newest backtest window seen: the completed run with the latest ``window_to``.

        ``data_source`` limits the runs considered ("live" or "mock"; None =
        every run). Returns the window columns of that run (all None when no
        completed run has a window) and ``run_id``, plus counts over the
        completed runs considered: ``completed_runs``, ``runs_on_latest``
        (ending on the latest ``window_to``), ``runs_before_latest`` (ending
        earlier) and ``runs_without_window`` (no recorded window).

        Among runs on the latest ``window_to`` the one with the most sessions
        wins, then one that records ``window_label`` and ``slippage_setting``
        (a run stored without them never hides them), then the newest.
        """
        where, params = "status = 'completed'", []
        if data_source is not None:
            where += " AND data_source = ?"
            params.append(data_source)
        newest = self.conn.execute(
            f"SELECT id, {', '.join(WINDOW_COLUMNS)} FROM backtest_runs "
            f"WHERE {where} AND window_to IS NOT NULL "
            "ORDER BY window_to DESC, (window_sessions IS NULL) ASC, window_sessions DESC,"
            " (window_label IS NULL) ASC, (slippage_setting IS NULL) ASC, id DESC LIMIT 1",
            params,
        ).fetchone()
        newest_to = newest["window_to"] if newest else None
        counts = self.conn.execute(
            "SELECT COUNT(*) AS total,"
            " COALESCE(SUM(window_to IS NULL), 0) AS unknown,"
            " COALESCE(SUM(window_to IS NOT NULL AND window_to < ?), 0) AS earlier,"
            " COALESCE(SUM(window_to = ?), 0) AS on_latest"
            f" FROM backtest_runs WHERE {where}",
            [newest_to, newest_to, *params],
        ).fetchone()
        return {
            "data_source": data_source,
            "run_id": newest["id"] if newest else None,
            **{c: (newest[c] if newest else None) for c in WINDOW_COLUMNS},
            "completed_runs": int(counts["total"]),
            "runs_on_latest": int(counts["on_latest"]),
            "runs_before_latest": int(counts["earlier"]),
            "runs_without_window": int(counts["unknown"]),
        }

    def runs_before_window(
        self,
        window_to: str,
        data_source: str,
        strategy_id: Optional[str] = None,
        min_metrics_version: int = 0,
    ) -> dict[str, Any]:
        """Completed runs that end before ``window_to`` or record no window.

        Over the completed runs of ``data_source`` (and ``strategy_id``, when
        given) with ``metrics_version >= min_metrics_version``: ``runs`` end
        before ``window_to`` (earliest / latest end ``window_to_min`` /
        ``window_to_max``), ``unknown_window_runs`` have no recorded window.
        The sweep plan preview's bound on the stale cached runs of a search
        space too large to look up candidate by candidate
        (``OptimizerManager.preview_sweep``): only such runs can be its
        cache hits.
        """
        where, params = "status = 'completed' AND data_source = ? AND COALESCE(metrics_version, 0) >= ?", [
            data_source, int(min_metrics_version)]
        if strategy_id is not None:
            where += " AND strategy_id = ?"
            params.append(strategy_id)
        row = self.conn.execute(
            "SELECT COALESCE(SUM(window_to IS NOT NULL AND window_to < ?), 0) AS stale,"
            " MIN(CASE WHEN window_to < ? THEN window_to END) AS lo,"
            " MAX(CASE WHEN window_to < ? THEN window_to END) AS hi,"
            " COALESCE(SUM(window_to IS NULL), 0) AS unknown"
            f" FROM backtest_runs WHERE {where}",
            [window_to, window_to, window_to, *params],
        ).fetchone()
        return {
            "runs": int(row["stale"]),
            "window_to_min": row["lo"],
            "window_to_max": row["hi"],
            "unknown_window_runs": int(row["unknown"]),
        }

    def batch_windows(self, batch_ids: list[int]) -> dict[int, dict[str, Any]]:
        """Backtest-window aggregate of each batch's completed member runs.

        Members are batch membership plus the producing batch (cached runs
        included), as for ``get_backtest_runs(batch_id=...)``. Per batch:
        ``window_from`` (earliest start), ``window_to`` (latest end),
        ``window_to_min`` (earliest end), ``windows_differ`` (the runs with a
        recorded window do not all share one ``window_from`` / ``window_to`` /
        ``window_sessions``), ``runs_with_window`` and ``runs_without_window``.
        Every requested batch gets an entry (nulls and zeros when it has no
        completed run).
        """
        ids = sorted({int(i) for i in batch_ids})
        out = {i: _empty_batch_window() for i in ids}
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            marks = ", ".join("?" * len(chunk))
            rows = self.conn.execute(
                "SELECT m.batch_id AS batch_id, MIN(r.window_from) AS window_from,"
                " MAX(r.window_to) AS window_to, MIN(r.window_to) AS window_to_min,"
                " COUNT(DISTINCT CASE WHEN r.window_to IS NOT NULL THEN"
                "   COALESCE(r.window_from, '') || '|' || r.window_to || '|' || COALESCE(r.window_sessions, '')"
                "   END) AS distinct_windows,"
                " COALESCE(SUM(r.window_to IS NOT NULL), 0) AS known,"
                " COALESCE(SUM(r.window_to IS NULL), 0) AS unknown"
                f" FROM (SELECT batch_id, run_id FROM batch_runs WHERE batch_id IN ({marks})"
                f"       UNION SELECT batch_id, id FROM backtest_runs WHERE batch_id IN ({marks})) m"
                " JOIN backtest_runs r ON r.id = m.run_id"
                " WHERE r.status = 'completed' GROUP BY m.batch_id",
                [*chunk, *chunk],
            ).fetchall()
            for row in rows:
                out[row["batch_id"]] = {
                    "window_from": row["window_from"],
                    "window_to": row["window_to"],
                    "window_to_min": row["window_to_min"],
                    "windows_differ": int(row["distinct_windows"] or 0) > 1,
                    "runs_with_window": int(row["known"]),
                    "runs_without_window": int(row["unknown"]),
                }
        return out

    def count_backtest_runs(
        self,
        batch_id: Optional[int] = None,
        status: Optional[str] = None,
        strategy_id: Optional[str] = None,
        run_ids: Optional[list[int]] = None,
        max_id: Optional[int] = None,
        entry_mode: Optional[str] = None,
        scan_interval_minutes: Optional[int] = None,
    ) -> int:
        """Count backtest runs with optional filters."""
        where, params = self._run_filters(
            batch_id, status, strategy_id, run_ids, max_id,
            entry_mode=entry_mode, scan_interval_minutes=scan_interval_minutes,
        )
        cursor = self.conn.cursor()
        cursor.execute(f"SELECT COUNT(*) FROM backtest_runs WHERE {where}", params)
        return cursor.fetchone()[0]


def _entry_window_columns(params: Optional[dict[str, Any]]) -> dict[str, Any]:
    """Extract entry timing window & scan interval columns from a run's parameters."""
    p = params or {}
    mode_raw = p.get("ENTRY_MODE") or p.get("entry_mode")
    mode = str(mode_raw).strip().lower() if mode_raw is not None and str(mode_raw).strip() else None
    start = p.get("ENTRY_TIME_START") or p.get("window_start")
    end = p.get("ENTRY_TIME_END") or p.get("window_end")
    wm_raw = p.get("ENTRY_WINDOW_MINUTES") if p.get("ENTRY_WINDOW_MINUTES") is not None else p.get("window_minutes")
    si_raw = p.get("SCAN_INTERVAL_MINUTES") if p.get("SCAN_INTERVAL_MINUTES") is not None else p.get("scan_interval_minutes")
    pol_raw = p.get("CONDITION_POLICY") or p.get("condition_policy")
    pol = str(pol_raw).strip().lower() if pol_raw is not None and str(pol_raw).strip() else None

    if mode is None and (wm_raw is not None or si_raw is not None):
        mode = "window"
    try:
        wm = int(wm_raw) if wm_raw is not None and not isinstance(wm_raw, bool) else None
    except (TypeError, ValueError):
        wm = None
    try:
        si = int(si_raw) if si_raw is not None and not isinstance(si_raw, bool) else None
    except (TypeError, ValueError):
        si = None
    if mode == "window" and si is None:
        si = 1
    if mode == "window" and pol is None:
        pol = "first_match"

    if start is not None and end is not None and wm is None and mode == "window":
        try:
            from .signals.schedule import parse_clock_time
            sm, em = parse_clock_time(str(start)), parse_clock_time(str(end))
            if sm is not None and em is not None and em > sm:
                wm = em - sm
        except Exception:
            pass

    return {
        "entry_mode": mode,
        "entry_window_start": str(start) if start is not None else None,
        "entry_window_end": str(end) if end is not None else None,
        "entry_window_minutes": wm,
        "scan_interval_minutes": si,
        "condition_policy": pol,
    }


#: Scalar metric columns of backtest_runs (names match backend.metrics keys).
RUN_METRIC_COLUMNS: tuple[str, ...] = (
    "total_pnl", "net_pnl", "gross_pnl", "total_commissions", "avg_trade_pnl",
    "largest_win", "largest_loss", "trade_count", "winning_trades", "losing_trades",
    "breakeven_trades", "win_rate", "profit_factor", "expectancy", "max_drawdown",
    "max_drawdown_pct", "sharpe_ratio", "sortino_ratio", "calmar_ratio", "mar_ratio", "recovery_factor",
    "volatility", "cagr_pct", "total_return_pct", "starting_capital", "final_equity",
    "best_day", "worst_day", "fills_count", "session_count", "stats_basis",
    "avg_holding_time_minutes", "avg_winning_trade", "avg_losing_trade",
    "consecutive_wins", "consecutive_losses", "largest_trade_pct",
)

#: metrics dict key -> JSON column.
RUN_JSON_FIELDS: dict[str, str] = {
    "seasonality_hourly": "seasonality_hourly_json",
    "seasonality_daily": "seasonality_daily_json",
    "seasonality_weekday": "seasonality_weekday_json",
    "equity_curve": "equity_curve_json",
    "warnings": "warnings_json",
}

#: Columns /api/runs may sort by.
RUN_SORT_FIELDS: frozenset[str] = frozenset({
    "id", "created_at", "updated_at", "strategy_id", "status", "batch_id",
    *(c for c in RUN_METRIC_COLUMNS if c != "stats_basis"),
    "window_from", "window_to", "window_sessions",
})

_RAW_COLUMNS = frozenset({"raw_preview_response_json", "raw_preview_response_z"})

_HEAVY_RUN_COLUMNS = frozenset({
    "equity_curve_json", "seasonality_daily_json", "starlark_code", *_RAW_COLUMNS,
})

#: Raw platform payloads whose compact JSON is at least this many bytes are
#: stored zlib-compressed in ``raw_preview_response_z`` (a live 1000-session
#: payload is ~165 KB as text, ~19 KB compressed); smaller ones stay readable
#: text in ``raw_preview_response_json``. Exactly one of the two is set.
RAW_COMPRESS_MIN_BYTES = 4096
RAW_COMPRESS_LEVEL = 6


class RawPayloadError(ValueError):
    """A stored raw payload could not be decompressed or decoded."""


def encode_raw_payload(value: Any) -> tuple[Optional[str], Optional[bytes]]:
    """``(text, compressed)`` column values for a raw platform payload."""
    if value is None:
        return None, None
    text = _json_text(value)
    data = text.encode("utf-8")
    if len(data) < RAW_COMPRESS_MIN_BYTES:
        return text, None
    return None, zlib.compress(data, RAW_COMPRESS_LEVEL)


def has_raw_payload(row: dict[str, Any]) -> bool:
    """True when a run row stores a raw platform payload (either column)."""
    return bool(row.get("raw_preview_response_z") or row.get("raw_preview_response_json"))


def raw_payload_text(row: dict[str, Any]) -> Optional[str]:
    """The stored raw payload as JSON text (decompressed), or None.

    Raises :class:`RawPayloadError` when the stored bytes are corrupt.
    """
    blob = row.get("raw_preview_response_z")
    if blob:
        try:
            return zlib.decompress(blob).decode("utf-8")
        except (zlib.error, UnicodeDecodeError, TypeError) as exc:
            raise RawPayloadError(f"stored raw payload is corrupt: {exc}") from exc
    text = row.get("raw_preview_response_json")
    if isinstance(text, bytes):
        text = text.decode("utf-8", errors="replace")
    return text or None


def raw_payload(row: dict[str, Any]) -> Any:
    """The stored raw payload decoded from JSON, or None when none is stored.

    Raises :class:`RawPayloadError` when it is stored but unreadable.
    """
    text = raw_payload_text(row)
    if text is None:
        return None
    try:
        return json.loads(text)
    except ValueError as exc:
        raise RawPayloadError(f"stored raw payload is not JSON: {exc}") from exc


#: Rows whose window columns :meth:`Database._backfill_windows` must (re)read:
#: never scanned, or re-saved since (``updated_at`` moved on without them).
#: A marker that is not text (1, from builds before the marker was
#: ``updated_at``) means scanned, with nothing to compare.
_WINDOW_PENDING = ("window_scanned IS NULL OR (typeof(window_scanned) = 'text'"
                   " AND window_scanned IS NOT COALESCE(updated_at, ''))")


def _window_values(status: str, raw_response: Any, window: Optional[dict[str, Any]]) -> dict[str, Any]:
    """Window columns a save writes (the caller adds the ``window_scanned`` marker).

    Completed runs: the payload's window (:func:`backend.metrics.backtest_window`),
    overridden by the non-null values of ``window``. Other statuses: null.
    """
    values: dict[str, Any] = dict.fromkeys(WINDOW_COLUMNS)
    if status == "completed":
        try:
            values.update(backtest_window(raw_response))
        except Exception:  # a malformed payload never blocks storing the run
            logger.warning("Could not read the backtest window of a payload", exc_info=True)
        if window:
            values.update({k: v for k, v in normalise_window(window).items() if v is not None})
    return values


def _empty_batch_window() -> dict[str, Any]:
    return {
        "window_from": None, "window_to": None, "window_to_min": None,
        "windows_differ": False, "runs_with_window": 0, "runs_without_window": 0,
    }


def _db_value(value: Any) -> Any:
    """Convert a metric value for sqlite (Decimal -> str, non-finite -> NULL)."""
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, Decimal):
        return str(value) if value.is_finite() else None
    if isinstance(value, float):
        return value if value == value and value not in (float("inf"), float("-inf")) else None
    return value


def _optional_json(value: Any) -> Optional[str]:
    """JSON text of an optional value (``None`` stays NULL)."""
    return None if value is None else json.dumps(value)


def _json_text(value: Any) -> str:
    """Compact JSON (Decimal and other non-JSON scalars as strings)."""
    return json.dumps(value, separators=(",", ":"), default=str)


# Singleton accessor
_db: Optional[Database] = None


def get_database() -> Database:
    """Get or create the global database instance."""
    global _db
    if _db is None:
        _db = Database()
        _db.initialize()
    return _db