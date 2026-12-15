import sqlite3, json
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db")
full=json.loads(c.execute("SELECT params_json FROM backtest_runs WHERE id=125").fetchone()[0])
code_txt=generate_strategy_code("x", {**full,"signal_type":"orb"})
for key in ("PLATFORM_ENTRY_WINDOW","ENTRY_TIME_START","ENTRY_TIME_END","ORB_RANGE_END"):
    print([l.strip() for l in code_txt.split("\n") if l.startswith(key)][0])
print("between:", [l.strip() for l in code_txt.split("\n") if "between" in l][:2])
