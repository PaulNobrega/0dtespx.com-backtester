import sqlite3, json
c=sqlite3.connect("data/backtester.db")
for r in c.execute("SELECT id,status,created_at,total_pnl,trade_count,substr(coalesce(error_message,''),1,100) FROM backtest_runs WHERE batch_id=166 ORDER BY id"):
    print("RUN",r)
print("--- param hashes for 166 ---")
row=c.execute("SELECT params_json FROM backtest_runs WHERE batch_id=166 ORDER BY id DESC LIMIT 1").fetchone()
print("last params delta:", json.loads(row[0]).get("SHORT_PUT_DELTA") if row else None)
