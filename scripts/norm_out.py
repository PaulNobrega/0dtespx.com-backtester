import json, sqlite3
from backend.starlark_gen import generate_strategy_code, normalise_params, _pct
print("-- normalise_params on stored configs (what is emitted) --")
c=sqlite3.connect("data/backtester.db")
for sid in ("wt_orb_pcs_35d","ira_orb_pcs_30_60","ira_pcs_orb_buy","lib_0dte_35orb_pcs","ira_ccs_orb_sell","tw"):
    st,cfgj=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
    p=dict(json.loads(cfgj)); p["signal_type"]=st
    n=normalise_params({k:v for k,v in p.items() if not k.startswith("_")})
    print(f"{sid:22s} pad_pct={n.get('ORB_PADDING_PCT')} tp_pct={n.get('PROFIT_TARGET_PCT')} sl_pct={n.get('STOP_LOSS_PCT')} move_close={n.get('MOVE_FROM_CLOSE')} short_delta={n.get('SHORT_PUT_DELTA')}")
