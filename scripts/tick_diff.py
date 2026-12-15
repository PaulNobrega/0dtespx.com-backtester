import json, sqlite3, difflib
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db")
def gen(sid):
    st,cfgj=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
    p=dict(json.loads(cfgj)); p["signal_type"]=st
    return generate_strategy_code(sid,p)
A=gen("wt_orb_pcs_35d").split("\n")
B=gen("ira_pcs_orb_buy").split("\n")
def body(ls):
    i=next(i for i,l in enumerate(ls) if l.startswith("def on_tick"))
    j=next((i for i,l in enumerate(ls[i+1:],i+1) if l.startswith("def ")), len(ls))
    return ls[i:j]
a=body(A); b=body(B)
print("\n".join(difflib.unified_diff(a,b,"wt_orb_pcs_35d","ira_pcs_orb_buy",lineterm="",n=2)))
