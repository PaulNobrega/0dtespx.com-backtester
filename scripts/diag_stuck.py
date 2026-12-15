import sqlite3
c=sqlite3.connect("data/backtester.db")
for r in c.execute("SELECT id,status,started_at,updated_at,substr(coalesce(error_message,''),1,70) FROM sweep_batches WHERE id>=166"):
    print("BATCH",r)
for r in c.execute("SELECT id,status,created_at,trade_count,substr(coalesce(error_message,''),1,70) FROM backtest_runs WHERE batch_id>=163"):
    print("RUN",r)
