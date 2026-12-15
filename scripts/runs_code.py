import json, sqlite3
c=sqlite3.connect("data/backtester.db")
r=c.execute("SELECT id,strategy_id,starlark_code,status FROM backtest_runs WHERE id IN (91,92,93,111,112,113,123,124,125)").fetchall()
for rid,sid,code,st in r:
    print(rid,sid,st,"len",len(code or ""), (code or "")[:40].replace("\n","|"))
