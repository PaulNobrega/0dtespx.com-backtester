import sqlite3
c=sqlite3.connect("data/backtester.db")
cols=[x[1] for x in c.execute("PRAGMA table_info(backtest_runs)")]
print(cols)
print("runs by data_source/status:")
for r in c.execute("SELECT data_source, status, COUNT(*) FROM backtest_runs GROUP BY data_source,status"): print("  ",r)
print("batches by mode/status:")
for r in c.execute("SELECT sweep_mode,status,COUNT(*) FROM sweep_batches GROUP BY sweep_mode,status"): print("  ",r)
print("distinct strategy_ids in runs:", c.execute("SELECT COUNT(DISTINCT strategy_id) FROM backtest_runs").fetchone()[0])
