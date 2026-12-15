import sqlite3, json
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db"); c.row_factory=sqlite3.Row
for sid in ("gex_regime_iron_fly","ira_orb_pcs_30_60"):
    row=c.execute("SELECT signal_type, signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
    p=json.loads(row["signal_config_json"])
    code=generate_strategy_code(sid,{**p,"signal_type":row["signal_type"]})
    i=code.index("def on_tick")
    gate=[l.strip() for l in code[i:i+1800].split("\n") if l.strip().startswith(("if ","vix","gex","return","EMA","SMA"))]
    print("==",sid); print("\n".join(gate[:14]))
