import json, sqlite3, difflib
c=sqlite3.connect("data/backtester.db")
old=c.execute("SELECT starlark_code,params_json FROM backtest_runs WHERE id=91").fetchone()
oc, pj = old
p=json.loads(pj)
print("runs params keys:", sorted(p)[:12])
from backend.starlark_gen import generate_strategy_code
new=generate_strategy_code("put_debit_ma_crossover", {**p,"signal_type":"trend"})
print("old len",len(oc),"new len",len(new))
d=[l for l in difflib.unified_diff(oc.split("\n"),new.split("\n"),lineterm="",n=1) if l.startswith(("+","-")) and not l.startswith(("+++","---"))]
print("\n".join(d[:40]))
