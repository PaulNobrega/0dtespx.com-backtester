import sqlite3, json
c=sqlite3.connect("data/backtester.db")
cols=[r[1] for r in c.execute("PRAGMA table_info(backtest_runs)")]
print("equity_curve_json column present:", "equity_curve_json" in cols)
