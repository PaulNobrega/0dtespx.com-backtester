import json, sqlite3
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db")
sid,nm,st,cfg,stored=c.execute("SELECT strategy_id,name,signal_type,signal_config_json,starlark_code FROM strategies WHERE strategy_id='wt_orb_pcs_35d'").fetchone()
p=json.loads(cfg)
print("cfg keys sample:", {k:p[k] for k in list(p)[:8]})
print("ORB keys:", {k:v for k,v in p.items() if "ORB" in k or "orb" in k})
