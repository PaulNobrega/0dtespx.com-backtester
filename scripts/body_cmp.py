import json, sqlite3, difflib
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db")
sid,st,cfgj=c.execute("SELECT strategy_id,signal_type,signal_config_json FROM strategies WHERE strategy_id='wt_orb_pcs_35d'").fetchone()
base=dict(json.loads(cfgj)); base["signal_type"]=st
a=generate_strategy_code(sid,dict(base))
b=generate_strategy_code(sid,{**base,"ORB_TIME_START":"09:31","ORB_TIME_END":"11:00"})
print("=== BODY 300-360 (no-pair) ===")
print("\n".join(a.split("\n")[298:360]))
print("=== BODY 300-365 (time-pair) ===")
print("\n".join(b.split("\n")[300:365]))
