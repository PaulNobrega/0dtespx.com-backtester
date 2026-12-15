import json, sqlite3, urllib.request
with urllib.request.urlopen("http://127.0.0.1:8000/api/runs?batch_id=139",timeout=60) as r: b=json.loads(r.read().decode())
print("batch139",b.get("total"),[ (x["strategy_id"],x.get("status")) for x in b.get("runs",[])])
c=sqlite3.connect("data/backtester.db")
for r in c.execute("SELECT id,strategy_id,status,trade_count,total_pnl,error_message FROM backtest_runs WHERE strategy_id='price_vs_ma_trend_debit'"):
    print("run",r)
