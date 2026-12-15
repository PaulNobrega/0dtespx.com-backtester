import json, sqlite3
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db")
def gen(sid, overrides=None):
    st,cfgj=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
    p=dict(json.loads(cfgj)); p["signal_type"]=st
    if overrides: p.update(overrides)
    return generate_strategy_code(sid,p)
def show(label, txt):
    lines=txt.split("\n")
    start=next(i for i,l in enumerate(lines) if l.startswith("def on_tick"))
    body="\n".join(lines[start:])
    import re
    # gates excluding _track
    seg=body
    print("====",label)
    for l in seg.split("\n"):
        s=l.strip()
        if ("ctx.between" in s or "ctx.cmp" in s or s.startswith("if ") or s.startswith("return") or "streak" in s or "pad" in s or "open_trade" in s) and not s.startswith("#"):
            print("   ",s[:110])
for label,sid,ov in [
  ("zero_wt","wt_orb_pcs_35d",None),
  ("works_ira_buy","ira_pcs_orb_buy",None),
  ("works_ira_sell","ira_ccs_orb_sell",None),
]:
    try: show(label, gen(sid,ov))
    except StopIteration: print(label,"no on_tick")
