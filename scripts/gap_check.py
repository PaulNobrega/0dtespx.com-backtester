import json, urllib.request
with urllib.request.urlopen("http://127.0.0.1:8000/api/strategies",timeout=60) as r: st=json.loads(r.read().decode())
print("count",len(st),"sample keys",list(st[0]))
import sqlite3
c=sqlite3.connect("data/backtester.db")
done={r[0] for r in c.execute("SELECT DISTINCT strategy_id FROM backtest_runs WHERE status='completed' AND trade_count>0")}
traded={}
for r in c.execute("SELECT strategy_id,SUM(trade_count),SUM(total_pnl) FROM backtest_runs WHERE status='completed' GROUP BY strategy_id"):
    traded[r[0]]=(r[1],r[2])
zero_saved=[s["strategy_id"] for s in st if s["strategy_id"] not in done]
print("saved strategies with NO completed-or-traded run:",len(zero_saved))
for s in zero_saved: print("  ",s["strategy_id"],"|",s["name"])
