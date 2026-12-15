import json, sqlite3, re
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db")
for sid in ("wt_orb_pcs_35d","ira_ccs_orb_sell","orb_fade_credit_spread","orb_short_call_0dte","ira_orb_pcs_30_60","ira_pcs_orb_buy","lib_0dte_35orb_pcs"):
    st,cfgj=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
    p=dict(json.loads(cfgj)); p["signal_type"]=st
    t=generate_strategy_code(sid,p)
    pad=[l.strip() for l in t.split("\n") if "pad" in l and "pct" not in l.lower()][:4]
    print(sid, "| pad:", pad)
