import json, sqlite3
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db")
for sid in ("gex_regime_iron_fly","lib_4dte_pcs","price_vs_ma_trend_debit","put_debit_ma_crossover"):
    st,cfgj=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
    p=dict(json.loads(cfgj)); p["signal_type"]=st
    t=generate_strategy_code(sid,p)
    print("==",sid,"struct",p.get("STRUCTURE"),"gex",p.get("GEX_ENABLED"),"call",p.get("SHORT_CALL_DELTA"),"put",p.get("SHORT_PUT_DELTA"),"ema",p.get("EMA_ENABLED"),p.get("EMA_PRICE_MODE"),"sma",p.get("SMA_ENABLED"),p.get("SMA_PRICE_MODE"),"dte",p.get("DTE"))
    print("   find_strike:",[l.strip() for l in t.split("\n") if "find_strike" in l][:3])
    print("   state writes:",[l.strip() for l in t.split("\n") if "iv_rank" in l or "gex_total" in l][:3])
