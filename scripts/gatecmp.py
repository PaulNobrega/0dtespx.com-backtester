import sqlite3, json
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db"); c.row_factory=sqlite3.Row
full=json.loads(c.execute("SELECT params_json FROM backtest_runs WHERE id=125").fetchone()[0])
probe={"signal_type":"orb","STRUCTURE":"pcs","ORB_ENABLED":True,"SHORT_PUT_DELTA":0.2,
       "LONG_PUT_VALUE":5.0,"ORB_TIME_START":"09:31","ORB_TIME_END":"10:30",
       "DAYS_OF_WEEK":["Monday","Tuesday","Wednesday","Thursday","Friday"]}
a=generate_strategy_code("run", {**full,"signal_type":"orb"})
b=generate_strategy_code("run", probe)
ga=[l.strip() for l in a.split("\n") if l.strip().startswith(("if ","vix","EMA","SMA"))]
gb=[l.strip() for l in b.split("\n") if l.strip().startswith(("if ","vix","EMA","SMA"))]
print("== app-generated gates =="); print("\n".join(ga[:22]))
print("== probe gates (620 fills) =="); print("\n".join(gb[:22]))
