import json, sqlite3
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db")
row=c.execute("SELECT strategy_id,name,signal_type,signal_config_json,starlark_code FROM strategies WHERE strategy_id='wt_orb_pcs_35d'").fetchone()
sid,nm,st,cfg,stored=row
p=json.loads(cfg)
gen=generate_strategy_code(sid, {"signal_type":st, **p})
print("stored len",len(stored),"gen len",len(gen))
so=[l for l in stored.split("\n") if "between" in l or "orb_high" in l]
go=[l for l in gen.split("\n") if "between" in l or "orb_high" in l]
for l in so[:6]: print("STORED",l)
for l in go[:6]: print("GEN   ",l)
