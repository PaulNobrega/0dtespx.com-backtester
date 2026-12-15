import sqlite3, json
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db"); c.row_factory=sqlite3.Row
row=c.execute("SELECT signal_type, signal_config_json FROM strategies WHERE strategy_id='ira_orb_pcs_30_60'").fetchone()
p=json.loads(row["signal_config_json"])
code=generate_strategy_code("i", {**p,"signal_type":row["signal_type"]})
print([l.strip() for l in code.split("\n") if "ctx.between" in l][:3])
