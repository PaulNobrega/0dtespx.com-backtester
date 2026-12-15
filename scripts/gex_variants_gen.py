import json, sqlite3
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db")
sid="gex_regime_iron_fly"
st,cfgj=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
base=dict(json.loads(cfgj)); base["signal_type"]=st
variants={
 "pct_as_stored":{},
 "pct_times_100":{**base,"GEX_FROM_CALL_WALL_PCT":100,"GEX_FROM_PUT_WALL_PCT":100},
 "min_zero_width_25":{**base,"GEX_MIN":0.0,"WING_WIDTH":25},
 "min_zero_pct":{**base,"GEX_MIN":0.0},
}
for label,ov in variants.items():
    p=dict(base); p.update(ov)
    p.pop("GEX_ENABLED",None) if False else None
    t=generate_strategy_code(sid,p)
    gl=[l.strip() for l in t.split("\n") if "gex_from" in l and "ctx.cmp" in l]
    print(label,"|",gl[:4])
