import json, sqlite3
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db")
for sid in ("gex_regime_iron_fly","lib_4dte_pcs","price_vs_ma_trend_debit"):
    st,cfgj=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
    p=dict(json.loads(cfgj)); p["signal_type"]=st
    t=generate_strategy_code(sid,p)
    lines=t.split("\n")
    print("=====",sid,"signal",st,"struct",p.get("STRUCTURE"),"gex_enabled",p.get("GEX_ENABLED"),"gex_min",p.get("GEX_MIN"),"dir",p.get("DIRECTION"))
    for i,l in enumerate(lines):
        s=l.strip()
        if s.startswith("def on_tick"):
            print("\n".join(lines[i:i+42])); break
