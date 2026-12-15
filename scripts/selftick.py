import json, sqlite3
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db")
full=json.loads(c.execute("SELECT params_json FROM backtest_runs WHERE id=125").fetchone()[0])
t=generate_strategy_code("x", {**full,"signal_type":"orb"})
i=t.index("def on_tick"); print(t[i:t.index("def on_order_filled", i)])
