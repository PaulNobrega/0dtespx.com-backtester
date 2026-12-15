import json, sqlite3
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db")
sid,nm,st,cfg,stored=c.execute("SELECT strategy_id,name,signal_type,signal_config_json,starlark_code FROM strategies WHERE strategy_id='wt_orb_pcs_35d'").fetchone()
p=dict(json.loads(cfg)); p["signal_type"]=st
gen=generate_strategy_code(sid,p)
d=[l for l in gen.split("\n") if "orb" in l.lower()]
print("GEN orb lines:"); [print("   ",repr(l)) for l in d]
