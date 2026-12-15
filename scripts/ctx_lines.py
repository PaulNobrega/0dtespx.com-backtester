import json, sqlite3, re
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db")
sid,nm,st,cfg,stored=c.execute("SELECT strategy_id,name,signal_type,signal_config_json,starlark_code FROM strategies WHERE strategy_id='wt_orb_pcs_35d'").fetchone()
p=dict(json.loads(cfg)); p["signal_type"]=st
gen=generate_strategy_code(sid,p)
lines=gen.split("\n")
start=next(i for i,l in enumerate(lines) if "ctx.between" in l and "orb" in "".join(lines[i:i+8]).lower())
for i in range(start-6,start+14): print(i,repr(lines[i]))
