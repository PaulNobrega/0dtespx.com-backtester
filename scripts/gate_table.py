import json, sqlite3
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db")
ids=["wt_orb_pcs_35d","ira_pcs_orb_buy","ira_orb_pcs_30_60","ira_orb_ccs_30_60","ira_ccs_25_60_open","lib_0dte_35orb_pcs","lib_0dte_call_orb_high","orb_iron_condor","ira_pcs_momentum_buy","iv_regime_switcher","gex_regime_iron_fly","price_vs_ma_trend_debit","orb_up_call_debit","orb_down_put_debit","put_debit_ma_crossover","lib_4dte_pcs"]
for sid in ids:
    st,cfgj=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
    p=dict(json.loads(cfgj)); p["signal_type"]=st
    t=generate_strategy_code(sid,p)
    g=[l.strip() for l in t.split("\n") if "not ctx.between" in l]
    pad=[l.strip() for l in t.split("\n") if "pad = spx" in l]
    vix=[l.strip() for l in t.split("\n") if "if vix" in l or "if vix >" in l]
    ivr=[l.strip() for l in t.split("\n") if "ivr" in l][:2]
    print(f"{sid:26s} gate={g} pad={pad} vix={vix} iv={ivr}")
