import json, sqlite3
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db")
sid,st,cfgj=c.execute("SELECT strategy_id,signal_type,signal_config_json FROM strategies WHERE strategy_id='wt_orb_pcs_35d'").fetchone()
base=dict(json.loads(cfgj)); base["signal_type"]=st
for label,extra in (("no_pair",{}),("with_time",{"ORB_TIME_START":"09:31","ORB_TIME_END":"11:00"}),("no_range",{"ORB_RANGE_END":None})):
    t=generate_strategy_code(sid,{**base,**extra})
    re_=[l for l in t.split("\n") if "ctx.between" in l]
    pad=[l.strip() for l in t.split("\n") if "pad = spx" in l]
    print(label,"|",re_, "|", pad)
