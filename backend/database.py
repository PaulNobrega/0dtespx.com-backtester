"""SQLite database with WAL mode, migrations, and CRUD operations."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional

from .config import get_settings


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

        # Backtest runs table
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
                
                -- Core P&L metrics
                total_pnl DECIMAL,
                net_pnl DECIMAL,
                gross_pnl DECIMAL,
                total_commissions DECIMAL,
                avg_trade_pnl DECIMAL,
                largest_win DECIMAL,
                largest_loss DECIMAL,
                
                -- Win/loss statistics
                trade_count INTEGER,
                winning_trades INTEGER,
                losing_trades INTEGER,
                win_rate REAL,
                profit_factor REAL,
                expectancy REAL,
                
                -- Risk metrics
                max_drawdown DECIMAL,
                max_drawdown_pct REAL,
                sharpe_ratio REAL,
                sortino_ratio REAL,
                calmar_ratio REAL,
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

                                -- Platform-reported per-session equity, plotted verbatim
                                equity_curve_json TEXT,

                -- Additional metrics
                consecutive_wins INTEGER,
                consecutive_losses INTEGER,
                largest_trade_pct REAL,
                
                FOREIGN KEY (batch_id) REFERENCES sweep_batches(id)
            )
        """)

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
            ],
            "sweep_batches": [
                ("grid_params_json", "TEXT"),
            ],
            "strategies": [],
        })

        self.conn.commit()
        self._initialized = True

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
    ) -> str:
        """Save or update a strategy. Returns strategy UUID.

        ``strategy_id`` is the trader-facing identity, so rebuilding an existing
        strategy must update its row (preserving the UUID that sweep history and
        runs reference) instead of inserting a second row. Only a genuinely new
        ``strategy_id`` allocates a fresh UUID.
        """
        import uuid

        now = datetime.now(timezone.utc).isoformat()

        cursor = self.conn.cursor()
        cursor.execute("SELECT id FROM strategies WHERE strategy_id = ?", (strategy_id,))
        existing = cursor.fetchone()
        if existing:
            strategy_uuid = existing["id"]
            cursor.execute(
                """
                UPDATE strategies
                SET name = ?, signal_type = ?, signal_config_json = ?,
                    starlark_code = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    name,
                    signal_type,
                    json.dumps(signal_config),
                    starlark_code,
                    now,
                    strategy_uuid,
                ),
            )
        else:
            strategy_uuid = str(uuid.uuid4())
            cursor.execute(
                """
                INSERT INTO strategies
                (id, name, strategy_id, signal_type, signal_config_json,
                 starlark_code, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    strategy_uuid,
                    name,
                    strategy_id,
                    signal_type,
                    json.dumps(signal_config),
                    starlark_code,
                    now,
                    now,
                ),
            )
        self.conn.commit()
        return strategy_uuid

    def get_strategy(self, strategy_uuid: str) -> Optional[dict[str, Any]]:
        """Get a strategy by UUID."""
        cursor = self.conn.cursor()
        cursor.execute("SELECT * FROM strategies WHERE id = ?", (strategy_uuid,))
        row = cursor.fetchone()
        if row:
            return dict(row)
        return None

    def update_strategy(
        self,
        strategy_uuid: str,
        name: str,
        signal_config: dict[str, Any],
        starlark_code: str,
    ) -> bool:
        """Update a strategy's name, config, and code. Returns True if updated."""
        now = datetime.now(timezone.utc).isoformat()
        cursor = self.conn.cursor()
        cursor.execute(
            """
            UPDATE strategies
            SET name = ?, signal_config_json = ?, starlark_code = ?, updated_at = ?
            WHERE id = ?
            """,
            (name, json.dumps(signal_config), starlark_code, now, strategy_uuid),
        )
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
    ) -> int:
        """Create a new sweep batch. Returns batch ID."""
        now = datetime.now(timezone.utc).isoformat()

        cursor = self.conn.cursor()
        cursor.execute(
            """
            INSERT INTO sweep_batches
            (name, strategy_ids_json, sweep_mode, objective_metric, objective_direction,
             budget_pct, overwrite_existing, concurrency, status, total_combinations, created_at, updated_at,
             grid_params_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?)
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
            ),
        )
        self.conn.commit()
        return cursor.lastrowid

    def update_sweep_batch_status(self, batch_id: int, status: str, error_message: Optional[str] = None) -> None:
        """Update batch status."""
        now = datetime.now(timezone.utc).isoformat()
        cursor = self.conn.cursor()

        if status == "running":
            cursor.execute(
                "UPDATE sweep_batches SET status = ?, started_at = ?, updated_at = ? WHERE id = ?",
                (status, now, now, batch_id),
            )
        elif status == "completed":
            cursor.execute(
                "UPDATE sweep_batches SET status = ?, completed_at = ?, updated_at = ? WHERE id = ?",
                (status, now, now, batch_id),
            )
        else:
            cursor.execute(
                "UPDATE sweep_batches SET status = ?, updated_at = ?, error_message = ? WHERE id = ?",
                (status, now, error_message, batch_id),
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

    def list_sweep_batches(self, limit: int = 50) -> list[dict[str, Any]]:
        """List sweep batches, newest first."""
        cursor = self.conn.cursor()
        cursor.execute(
            "SELECT * FROM sweep_batches ORDER BY created_at DESC LIMIT ?",
            (limit,),
        )
        return [dict(row) for row in cursor.fetchall()]

    def delete_sweep_batch(self, batch_id: int) -> bool:
        """Delete a sweep batch and its backtest runs. Returns True if deleted."""
        cursor = self.conn.cursor()
        cursor.execute("DELETE FROM backtest_runs WHERE batch_id = ?", (batch_id,))
        cursor.execute("DELETE FROM sweep_batches WHERE id = ?", (batch_id,))
        self.conn.commit()
        return cursor.rowcount > 0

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
        self.conn.commit()
        return cursor.rowcount > 0

    def delete_runs_for_batch(self, batch_id: int) -> int:
        """Delete all backtest runs for a batch. Returns number deleted."""
        cursor = self.conn.cursor()
        cursor.execute("DELETE FROM backtest_runs WHERE batch_id = ?", (batch_id,))
        self.conn.commit()
        return cursor.rowcount

    def get_run_by_param_hash(self, param_hash: str) -> Optional[dict[str, Any]]:
        """Get a backtest run by param hash."""
        cursor = self.conn.cursor()
        cursor.execute("SELECT * FROM backtest_runs WHERE param_hash = ?", (param_hash,))
        row = cursor.fetchone()
        if row:
            return dict(row)
        return None

    @staticmethod
    def _percent_metric(value):
        """Store a rate column as its percentage form (65 == 65%)."""
        if value is None:
            return None
        try:
            num = float(value)
        except (TypeError, ValueError):
            return value
        return num * 100.0 if abs(num) <= 1.0 and num >= 0.0 else num
    def save_backtest_run(
        self,
        batch_id: int,
        param_hash: str,
        strategy_id: str,
        params: dict[str, Any],
        starlark_code: str,
        status: str,
        metrics: Optional[dict[str, Any]] = None,
        raw_response: Optional[dict[str, Any]] = None,
        error_message: Optional[str] = None,
        data_source: str = "live",
    ) -> int:
        """Save or update a backtest run. Returns run ID."""
        now = datetime.now(timezone.utc).isoformat()

        # Prepare metric fields
        metric_fields = {
            "total_pnl": metrics.get("total_pnl") if metrics else None,
            "net_pnl": metrics.get("net_pnl") if metrics else None,
            "gross_pnl": metrics.get("gross_pnl") if metrics else None,
            "total_commissions": metrics.get("total_commissions") if metrics else None,
            "avg_trade_pnl": metrics.get("avg_trade_pnl") if metrics else None,
            "largest_win": metrics.get("largest_win") if metrics else None,
            "largest_loss": metrics.get("largest_loss") if metrics else None,
            "trade_count": metrics.get("trade_count") if metrics else None,
            "winning_trades": metrics.get("winning_trades") if metrics else None,
            "losing_trades": metrics.get("losing_trades") if metrics else None,
            # win_rate is stored as a percentage (calculate_win_rate returns
            # 0-100); platform previews arrive as fractions, so normalise here.
            "win_rate": self._percent_metric(metrics.get("win_rate")) if metrics else None,
            "profit_factor": metrics.get("profit_factor") if metrics else None,
            "expectancy": metrics.get("expectancy") if metrics else None,
            "max_drawdown": metrics.get("max_drawdown") if metrics else None,
            "cagr_pct": metrics.get("cagr_pct") if metrics else None,
            "max_drawdown_pct": metrics.get("max_drawdown_pct") if metrics else None,
            "sharpe_ratio": metrics.get("sharpe_ratio") if metrics else None,
            "sortino_ratio": metrics.get("sortino_ratio") if metrics else None,
            "calmar_ratio": metrics.get("calmar_ratio") if metrics else None,
            "volatility": metrics.get("volatility") if metrics else None,
            "avg_holding_time_minutes": metrics.get("avg_holding_time_minutes") if metrics else None,
            "avg_winning_trade": metrics.get("avg_winning_trade") if metrics else None,
            "avg_losing_trade": metrics.get("avg_losing_trade") if metrics else None,
            "consecutive_wins": metrics.get("consecutive_wins") if metrics else None,
            "consecutive_losses": metrics.get("consecutive_losses") if metrics else None,
            "largest_trade_pct": metrics.get("largest_trade_pct") if metrics else None,
            "seasonality_hourly_json": json.dumps(metrics.get("seasonality_hourly")) if metrics and metrics.get("seasonality_hourly") else None,
            "seasonality_daily_json": json.dumps(metrics.get("seasonality_daily")) if metrics and metrics.get("seasonality_daily") else None,
            "seasonality_weekday_json": json.dumps(metrics.get("seasonality_weekday")) if metrics and metrics.get("seasonality_weekday") else None,
                        # The platform's own per-session rows; the chart plots this so the
                        # curve is measured data instead of an invented shape.
                        "equity_curve_json": (
                            json.dumps(metrics.get("equity_curve"))
                            if metrics and metrics.get("equity_curve") else None
                        ),
            # Synthetic mock runs must be distinguishable from platform backtests.
            "data_source": data_source or "live",
        }

        cursor = self.conn.cursor()

        # Check if exists
        existing = self.get_run_by_param_hash(param_hash)
        if existing:
            # Update existing
            set_clauses = [
                "batch_id = ?",
                "status = ?",
                "error_message = ?",
                "raw_preview_response_json = ?",
            ]
            params = [batch_id, status, error_message, json.dumps(raw_response) if raw_response else None]

            # Add metric updates
            for key, value in metric_fields.items():
                set_clauses.append(f"{key} = ?")
                params.append(str(value) if isinstance(value, Decimal) else value)

            params.append(param_hash)
            cursor.execute(
                f"UPDATE backtest_runs SET {', '.join(set_clauses)} WHERE param_hash = ?",
                params,
            )
            run_id = existing["id"]
        else:
            # Insert new
            columns = ["batch_id", "param_hash", "strategy_id", "params_json", "starlark_code", "status", "error_message", "raw_preview_response_json", "created_at"]
            values = [batch_id, param_hash, strategy_id, json.dumps(params), starlark_code, status, error_message, json.dumps(raw_response) if raw_response else None, now]

            placeholders = ["?"] * len(values)
            param_placeholders = ["?"] * len(metric_fields)

            all_columns = columns + list(metric_fields.keys())
            all_values = values + [str(v) if isinstance(v, Decimal) else v for v in metric_fields.values()]
            all_placeholders = placeholders + param_placeholders

            cursor.execute(
                f"INSERT INTO backtest_runs ({', '.join(all_columns)}) VALUES ({', '.join(all_placeholders)})",
                all_values,
            )
            run_id = cursor.lastrowid

        self.conn.commit()
        return run_id

    def get_backtest_runs(
        self,
        batch_id: Optional[int] = None,
        status: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """Get backtest runs with optional filters."""
        query = "SELECT * FROM backtest_runs WHERE 1=1"
        params: list[Any] = []

        if batch_id is not None:
            query += " AND batch_id = ?"
            params.append(batch_id)
        if status is not None:
            query += " AND status = ?"
            params.append(status)

        query += " ORDER BY created_at DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])

        cursor = self.conn.cursor()
        cursor.execute(query, params)
        return [dict(row) for row in cursor.fetchall()]

    def count_backtest_runs(
        self,
        batch_id: Optional[int] = None,
        status: Optional[str] = None,
    ) -> int:
        """Count backtest runs with optional filters."""
        query = "SELECT COUNT(*) FROM backtest_runs WHERE 1=1"
        params: list[Any] = []

        if batch_id is not None:
            query += " AND batch_id = ?"
            params.append(batch_id)
        if status is not None:
            query += " AND status = ?"
            params.append(status)

        cursor = self.conn.cursor()
        cursor.execute(query, params)
        return cursor.fetchone()[0]


# Singleton accessor
_db: Optional[Database] = None


def get_database() -> Database:
    """Get or create the global database instance."""
    global _db
    if _db is None:
        _db = Database()
        _db.initialize()
    return _db