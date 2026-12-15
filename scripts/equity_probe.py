import json, sqlite3
# Simulate exactly what the manager now does: build equity_curve from daily rows,
# save via Database.save_backtest_run, then read it back through the API mapping.
from backend.database import Database
db = Database("data/backtester.db")

metrics = {
    "equity_curve": [
        {"date": "2022-06-16", "pnl": 12.5, "num_filled": 2},
        {"date": "2022-06-17", "pnl": -8.25, "num_filled": 2},
        {"date": "2022-06-21", "pnl": 31.0, "num_filled": 3},
    ]
}
run_id = db.save_backtest_run(
    batch_id=None, param_hash="equity_probe_hash", strategy_id="equity_probe",
    params={"signal_type": "time"}, starlark_code="# probe", status="completed",
    metrics=metrics, raw_response={"source_hash": "probe"}, data_source="live",
)
row = db.get_run(run_id) if hasattr(db, "get_run") else db.conn.execute(
    "SELECT * FROM backtest_runs WHERE id = ?", (run_id,)).fetchone()
import sqlite3 as _s
cur = db.conn.execute("SELECT equity_curve_json, trade_count FROM backtest_runs WHERE id = ?", (run_id,))
raw = cur.fetchone()
print("stored json:", raw[0])
print("parsed:", json.loads(raw[0]))
# now exercise the exact model used by the API response
from backend.models import BacktestRun
m = BacktestRun.model_validate({
    "id": run_id, "batch_id": None, "strategy_id": "equity_probe",
    "params": {"signal_type": "time"}, "status": "completed",
    "equity_curve": raw[0], "created_at": "2026-01-01T00:00:00+00:00",
})
print("model equity_curve:", m.equity_curve)
db.close()
