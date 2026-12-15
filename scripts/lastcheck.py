import sqlite3, json
c=sqlite3.connect("data/backtester.db"); c.row_factory=sqlite3.Row
print(c.execute("SELECT id,name,status,total_combinations,completed_count,failed_count FROM sweep_batches ORDER BY id DESC LIMIT 6").fetchall())
have={r[0] for r in c.execute("SELECT DISTINCT strategy_id FROM backtest_runs WHERE total_pnl IS NOT NULL")}
allids=[r["strategy_id"] for r in c.execute("SELECT strategy_id FROM strategies")]
missing=[i for i in allids if i not in have]
print("missing:", missing)
