import json, sqlite3
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db")
for sid in ("price_vs_ma_trend_debit","put_debit_ma_crossover"):
    st,cfgj=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
    p=dict(json.loads(cfgj)); p["signal_type"]=st
    t=generate_strategy_code(sid,p)
    for rid in [x[0] for x in c.execute("SELECT id FROM backtest_runs WHERE strategy_id=? ORDER BY id DESC LIMIT 1",(sid,))]:
        old=c.execute("SELECT starlark_code FROM backtest_runs WHERE id=?",(rid,)).fetchone()[0]
        if old and len(old)>500:
            print("==",sid,"run",rid,"len",len(old))
            print("   old find_strike:",[l.strip() for l in old.split("\n") if "find_strike" in l][:3])
            print("   new find_strike:",[l.strip() for l in t.split("\n") if "find_strike" in l][:3])
            print("   old gate:",[l.strip() for l in old.split("\n") if "between" in l][:3])
            break
