import sqlite3, json
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db"); c.row_factory=sqlite3.Row
row=c.execute("SELECT signal_type, signal_config_json FROM strategies WHERE strategy_id='lib_0dte_35orb_pcs'").fetchone()
p=json.loads(row["signal_config_json"])
code=generate_strategy_code("lib", {**p,"signal_type":row["signal_type"]})
print("params:", {k:v for k,v in p.items() if "ORB" in k or "LONG" in k or "DELTA" in k})
i=code.index("def on_tick"); j=code.index("_manage(ctx)", i)
print(code[i:j][:1200])
