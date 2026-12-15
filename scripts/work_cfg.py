import json, sqlite3
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db")
cfgj=c.execute("SELECT signal_config_json FROM strategies WHERE strategy_id='ira_orc'").fetchone()
sid,st,cfgj=c.execute("SELECT strategy_id,signal_type,signal_config_json FROM strategies WHERE strategy_id='ira_ccs_orb_sell'").fetchone()
base=dict(json.loads(cfgj)); base["signal_type"]=st
t=generate_strategy_code(sid,base)
print("README-ish top:"); print("\n".join(t.split("\n")[:20]))
print("between lines:", [l.strip() for l in t.split("\n") if "ctx.between" in l])
print("pad:", [l.strip() for l in t.split("\n") if "pad = spx" in l])
