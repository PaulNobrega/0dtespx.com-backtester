import json, sqlite3
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db")
app=json.loads(c.execute("SELECT params_json FROM backtest_runs WHERE id=125").fetchone()[0])
p=dict(app); p.pop("STRUCTURE",None)
txt=generate_strategy_code("x", {**p,"STRUCTURE":"pcs","signal_type":"orb",
                                "ORB_TIME_START":"09:31","ORB_TIME_END":"11:00"})
lines=txt.split("\n")
for i in range(174,190): print(i+1,":",repr(lines[i]))
