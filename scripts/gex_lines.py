import json, sqlite3
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db")
sid="gex_regime_iron_fly"
st,cfgj=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
base=dict(json.loads(cfgj)); base["signal_type"]=st
t=generate_strategy_code(sid,dict(base))
for l in t.split("\n"):
    if "gex" in l.lower(): print(repr(l))
