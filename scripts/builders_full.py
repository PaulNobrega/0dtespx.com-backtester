import json, sqlite3
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db")
for sid in ("orb_up_call_debit","gex_regime_iron_fly","iv_regime_switcher"):
    st,cfgj=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
    p=dict(json.loads(cfgj)); p["signal_type"]=st
    t=generate_strategy_code(sid,p)
    lines=t.split("\n")
    i=next((k for k,l in enumerate(lines) if l.startswith("def build_")),None)
    j=next((k for k,l in enumerate(lines[i+1:],i+1) if l.startswith("def ")),len(lines))
    print("=====",sid)
    print("\n".join(lines[i:j]))
