import json, sqlite3
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db")
for sid in ("call_debit_ma_crossover","put_debit_ma_crossover","price_vs_ma_trend_debit","ira_pcs_trend_chaser"):
    st,cfgj=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
    p=dict(json.loads(cfgj)); p["signal_type"]=st
    t=generate_strategy_code(sid,p)
    lines=t.split("\n"); i=next(k for k,l in enumerate(lines) if l.startswith("def on_tick"))
    print("==",sid)
    for l in lines[i:i+26]:
        s=l.strip()
        if s: print("   ",s[:100])
