import json, sqlite3, difflib
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtespx".replace("px","0dtespx"))
def gen(sid):
    st,cfgj=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
    p=dict(json.loads(cfgj)); p["signal_type"]=st
    return generate_strategy_code(sid,p)
for sid in ("ira_orb_ccs_30_60","orb_up_call_debit","orb_down_put_debit"):
    b=gen(sid)
    st,cfgj=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
    p=dict(json.loads(cfgj)); p["signal_type"]=st
    # disable IV/VIX gates + move gates
    p2=dict(p); p2["IV_RANK_MAX"]=100; p2["VIX_MAX"]=100; p2["IV_ENABLED"]=False; p2["VIX_ENABLED"]=False
    p2["MOVE_FROM_TODAY_HIGH"]=0; p2["MOVE_FROM_TODAY_LOW"]=0
    a=generate_strategy_code(sid,p2)
    d=[l for l in difflib.unified_diff(b.split("\n"),a.split("\n"),lineterm="",n=0)]
    print("==",sid,"changes:",len(d))
    print("\n".join(x for x in d if x.startswith(("+","-")) and not x.startswith(("+++","---")))[:900])
