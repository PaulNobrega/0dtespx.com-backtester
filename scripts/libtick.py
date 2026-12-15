import sqlite3, json
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtest_ar" if False else "data/backtester.db"); c.row_factory=sqlite3.Row
row=c.execute("SELECT signal_type, signal_config_json FROM strategies WHERE strategy_id='lib_0dte_35orb_pcs'").fetchone()
p=json.loads(row["signal_config_json"])
code=generate_strategy_code("lib", {**p,"signal_type":row["signal_type"]})
i=code.index("def on_tick")
seg=code[i:i+2200]
print(seg[:1400])
