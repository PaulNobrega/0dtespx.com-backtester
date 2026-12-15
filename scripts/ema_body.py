import json, sqlite3
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db")
for sid in ("put_debit_ma_crossover","price_vs_ma_trend_debit"):
    st,cfgj=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
    p=dict(json.loads(cfgj)); p["signal_type"]=st
    t=generate_strategy_code(sid,p)
    print("=====",sid)
    print("\n".join(l for l in t.split("\n") if l.strip().startswith(("ema =","spx =","sma =","pe =","pp =","if spx","if pe","if pp","ctx.state[","if not","return"))][:22])
