import json, urllib.request, sqlite3
with urllib.request.urlopen("http://127.0.0.1:8000/api/strategies",timeout=60) as r: st=json.loads(r.read().decode())["strategies"]
c=sqlite3.connect("data/backtester.db")
done={r[0] for r in c.execute("SELECT DISTINCT strategy_id FROM backtest_runs WHERE status='completed' AND trade_count>0")}
print("saved",len(st),"with trades",len(done))
miss=[s["strategy_id"] for s in st if s["strategy_id"] not in done]
print("no-trade:",len(miss))
for m in miss: print("  ",m)
