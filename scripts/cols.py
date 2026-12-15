import sqlite3
c=sqlite3.connect("data/backtester.db")
cols=[r[1] for r in c.execute("PRAGMA table_info(backtest_runs)")]
print("has equity_curve_json:", "equity_curve_json" in cols)
print(cols)
