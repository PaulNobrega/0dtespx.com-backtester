import sqlite3
c=sqlite3.connect("data/backtester.db")
have={r[0] for r in c.execute("SELECT DISTINCT strategy_id FROM backtest_runs WHERE total_pnl IS NOT NULL")}
tot=c.execute("select count(*) from strategies").fetchone()[0]
print("strategies:",tot,"| real metrics:",len(have),"| remaining:",tot-len(have))
print("batches:", c.execute("select count(*) from sweep_batches").fetchone()[0])
