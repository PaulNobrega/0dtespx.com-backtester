import json, sqlite3
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db")
for sid in ("orb_up_call_debit","orb_down_put_debit","call_debit_ma_crossover","put_debit_ma_crossover","iv_regime_switcher","gex_regime_iron_fly"):
    st,cfgj=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
    p=dict(json.loads(cfgj)); p["signal_type"]=st
    t=generate_strategy_code(sid,p)
    print("==",sid,"signal",st)
    print("   dir",p.get("DIRECTION"),"struct",p.get("STRUCTURE"),"delta call",p.get("SHORT_CALL_DELTA"),"put",p.get("SHORT_PUT_DELTA"),"ivmax",p.get("IV_RANK_MAX"),"vixmax",p.get("VIX_MAX"))
    for l in t.split("\n"):
        s0=l.strip()
        if "def build_" in s0: print("   ",s0)
        if "find_strike" in s0: print("      ",s0[:100])
        if s0.startswith("DIRECTION") or s0.startswith("STRUCTURE"): print("   ",s0)
