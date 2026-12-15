import json, sqlite3
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db")
for sid in ("ira_orb_ccs_30_60","orb_up_call_debit","orb_down_put_debit"):
    st,cfgj=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
    p=dict(json.loads(cfgj)); p["signal_type"]=st
    t=generate_strategy_code(sid,p)
    lines=t.split("\n")
    i=next(i for i,l in enumerate(lines) if l.startswith("def on_tick"))
    j=next((k for k,l in enumerate(lines[i+1:],i+1) if l.startswith("def ")),len(lines))
    print("=====",sid)
    print("\n".join(lines[i:j]))
