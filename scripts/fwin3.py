import sqlite3, json
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db"); c.row_factory=sqlite3.Row
row=c.execute("SELECT signal_type, signal_config_json FROM strategies WHERE strategy_id='ira_orb_pcs_30_60'").fetchone()
p=json.loads(row["signal_config_json"])
print("ENTRY_TIME_START raw:", p.get("ENTRY_TIME_START"))
code=generate_strategy_code("i", {**p,"signal_type":"orb"})
for l in code.split("\n"):
    if "between" in l: print(l.strip())
