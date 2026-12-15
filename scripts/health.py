import sqlite3
c=sqlite3.connect("data/backtester.db")
print(c.execute("SELECT id,name,status FROM sweep_batches ORDER BY id DESC LIMIT 3").fetchall())
print("failed runs:", c.execute("select count(*) from backtest_runs where status='failed'").fetchone()[0])
