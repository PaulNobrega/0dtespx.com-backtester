import sqlite3, json
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db")
full=json.loads(c.execute("SELECT params_json FROM backtest_runs WHERE id=125").fetchone()[0])
code=generate_strategy_code("x", {**full,"signal_type":"orb"})
print("\n".join(l.strip() for l in code.split("\n") if "between" in l))
