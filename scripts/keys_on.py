import json, sqlite3
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db")
sid,st,cfgj=c.execute("SELECT strategy_id,signal_type,signal_config_json FROM strategies WHERE strategy_id='wt_orb_pcs_35d'").fetchone()
base=dict(json.loads(cfgj)); base["signal_type"]=st
t=generate_strategy_code(sid,base)
lines=t.split("\n")
print("total",len(lines))
for i,l in enumerate(lines):
    if l.startswith("def on_tick"): print("on_tick at",i)
print("\n".join(f"{i}: {l}" for i,l in enumerate(lines[308:345],start=308)))
