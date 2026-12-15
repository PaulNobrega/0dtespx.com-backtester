import sqlite3, json
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db"); c.row_factory=sqlite3.Row
row=c.execute("SELECT signal_type, signal_config_json FROM strategies WHERE strategy_id='wt_orb_pcs_35d'").fetchone()
p=json.loads(row["signal_config_json"])
code=generate_strategy_code("wt", {**p,"signal_type":row["signal_type"]})
print("ORB_TIME_START set?", "ORB_TIME_START" in p)
print([l.strip() for l in code.split("\n") if "ctx.between" in l][:4])
i=code.index("def on_tick"); print(code[i:i+520])
