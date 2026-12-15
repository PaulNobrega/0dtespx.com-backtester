import sqlite3, json
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db"); c.row_factory=sqlite3.Row
stored=c.execute("SELECT starlark_code FROM backtest_runs WHERE id=125").fetchone()["starlark_code"]
p=c.execute("SELECT params_json FROM backtest_runs WHERE id=125").fetchone()
params=json.loads(p[0]) if isinstance(p[0],str) else p[0]
mine=generate_strategy_code("wt_orb_pcs_35d", {**params,"signal_type":"orb"})
print("identical:", stored.strip()==mine.strip(), "| stored len", len(stored), "mine len", len(mine))
if stored.strip()!=mine.strip():
    a=stored.split("\n"); b=mine.split("\n")
    for i,(x,y) in enumerate(zip(a,b)):
        if x!=y:
            print("first diff line",i); print("STORED:",x); print("MINE  :",y); break
