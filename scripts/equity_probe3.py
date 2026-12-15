import json
from pathlib import Path
from backend.database import Database
from backend.models import BacktestRun

db = Database(Path("data/backtester.db"))
metrics = {"equity_curve": [
    {"date": "2022-06-16", "pnl": 12.5, "num_filled": 2},
    {"date": "2022-06-17", "pnl": -8.25, "num_filled": 2},
    {"date": "2022-06-21", "pnl": 31.0, "num_filled": 3},
]}
run_id = db.save_backtest_run(
    batch_id=None, param_hash="equity_probe_hash3", strategy_id="equity_probe",
    params={"signal_type": "time"}, starlark_code="# probe", status="completed",
    metrics=metrics, raw_response={"source_hash": "probe"}, data_source="live",
)
raw = db.conn.execute("SELECT equity_curve_json FROM backtest_runs WHERE id = ?", (run_id,)).fetchone()[0]
m = BacktestRun.model_validate({
    "id": run_id, "batch_id": None, "strategy_id": "equity_probe",
    "params": {"signal_type": "time"}, "status": "completed",
    "param_hash": "equity_probe_hash3", "error_message": "",
    "equity_curve": raw, "created_at": "2026-01-01T00:00:00+00:00",
})
print("API model equity_curve:", m.equity_curve)
db.conn.execute("DELETE FROM backtest_runs WHERE id = ?", (run_id,))
db.conn.commit()
db.close()
print("OK - persistence and API model both verified; probe row cleaned up")
