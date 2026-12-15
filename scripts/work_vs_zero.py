import json, sqlite3, difflib
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db")
def gen(sid, extra=None):
    st,cfgj=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
    p=dict(json.loads(cfgj)); p["signal_type"]=st
    if extra: p.update(extra)
    return generate_strategy_code(sid,p)
pairs=[("ira_ccs_orb_sell","ira_ccs_orb_sell"),
       ("whisper_orb_pcs_35d_1100","whisper_orb_pcs_35d_1100"),
       ("ira_pcs_orb_buy","ira_pcs_orb_buy"),
       ("wt_orb_pcs_35d","wt_orb_pcs_35d")]
for a,b in pairs:
    A=gen(a); B=gen(b)
    # compare the gate between lines
    ga=[l.strip() for l in A.split("\n") if "between" in l]
    gb=[l.strip() for l in B.split("\n") if "between" in l]
    pa=[l.strip() for l in A.split("\n") if "pad = spx" in l or "+ spx *" in l][:2]
    pb=[l.strip() for l in B.split("\n") if "pad = spx" in l or "+ spx *" in l][:2]
    print(f"WORKS {a:24s} {ga} pad={pa}")
    print(f"ZERO  {b:24s} {gb} pad={pb}")
