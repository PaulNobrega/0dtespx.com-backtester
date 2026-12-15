import json, sqlite3
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db")
for sid in ("gex_short_strangle","gex_flip_regime_strangle","gex_regime_iron_fly","orb_short_call_0dte"):
    st,cfgj=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
    p=dict(json.loads(cfgj)); p["signal_type"]=st
    t=generate_strategy_code(sid,p)
    gl=[l.strip() for l in t.split("\n") if "cw <" in l or "pw <" in l or "g <" in l]
    print(sid,"fields",{k:p.get(k) for k in ("GEX_ENABLED","GEX_MIN","GEX_FROM_CALL_WALL_PCT","GEX_FROM_PUT_WALL_PCT","GEX_FROM_FLIP_PCT")},"| gates",gl)
