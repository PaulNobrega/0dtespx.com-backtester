import json, sqlite3
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db")
def gen(sid):
    st,cfgj=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
    p=dict(json.loads(cfgj)); p["signal_type"]=st
    return generate_strategy_code(sid,p)
for sid in ("wt_orb_pcs_35d","ira_pcs_orb_buy"):
    t=gen(sid)
    st,cfgj=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
    p=json.loads(cfgj)
    print("==",sid,"ORB_DIRECTION",p.get("ORB_DIRECTION"),"ORB_PADDING_PCT",p.get("ORB_PADDING_PCT"),"SHORT_PUT_DELTA",p.get("SHORT_PUT_DELTA"),"LONG_PUT",p.get("LONG_PUT_METHOD"),p.get("LONG_PUT_VALUE"))
    for l in t.split("\n"):
        s=l.strip()
        if "find_strike" in s or s.startswith("credit") or "snap_to_tick(credit)" in s: print("   ",s[:110])
    print()
