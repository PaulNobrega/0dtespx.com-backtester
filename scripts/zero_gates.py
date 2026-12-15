import json, sqlite3, re
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db")
rows=c.execute("SELECT strategy_id,signal_type,signal_config_json FROM strategies").fetchall()
zero={'gex_regime_iron_fly','ira_ccs_25_60_open','ira_orb_ccs_30_60','ira_orb_pcs_30_60','ira_pcs_momentum_buy','ira_pcs_orb_buy','iv_regime_switcher','lib_0dte_35orb_pcs','lib_0dte_call_orb_high','orb_down_put_debit','orb_iron_condor','orb_up_call_debit','put_debit_ma_crossover','wt_orb_pcs_35d'}
for sid,st,cfgj in rows:
    p=dict(json.loads(cfgj)); p["signal_type"]=st
    a=generate_strategy_code(sid, p)
    gates=[re.search(r'ctx\.between\("([^"]+)", "([^"]+)"\)', l) for l in a.split("\n") if "ctx.between" in l]
    gates=[(m.group(1),m.group(2)) for m in gates if m]
    # find get_gate lines (not in _track)
    in_track=False; g=[]
    for l in a.split("\n"):
        if l.startswith("def _track"): in_track=True
        if in_track and l.startswith("def ") and not l.startswith("def _track"): in_track=False
        if not in_track and "ctx.between" in l and "not ctx.between" in l:
            m=re.search(r'"([^"]+)", "([^"]+)"', l)
            if m: g.append((m.group(1),m.group(2)))
    print(("ZERO " if sid in zero else "ok   ")+f"{sid:28s} entry={p.get('ENTRY_TIME_START')}-{p.get('ENTRY_TIME_END')} range_end={p.get('ORB_RANGE_END')} gate={g[:1]}")
