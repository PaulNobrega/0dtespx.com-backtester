import json, sqlite3
c=sqlite3.connect("data/backtester.db")
for r in c.execute("SELECT id,params_json,trade_count,total_pnl,win_rate,status FROM backtest_runs WHERE batch_id=152"):
    print(r[0], "trades",r[2],"pnl",r[3],"wr",r[4],r[5])
    p=json.loads(r[1]); print("   delta",p.get("SHORT_PUT_DELTA"))
