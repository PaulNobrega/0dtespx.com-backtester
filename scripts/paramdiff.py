import sqlite3, json, asyncio
from backend.starlark_gen import generate_strategy_code

c=sqlite3.connect("data/backtester.db")
full=json.loads(c.execute("SELECT params_json FROM backtest_runs WHERE id=125").fetchone()[0])
probe={"signal_type":"orb","STRUCTURE":"pcs","ORB_ENABLED":True,"SHORT_PUT_DELTA":0.2,
       "LONG_PUT_VALUE":5.0,"ORB_TIME_START":"09:31","ORB_TIME_END":"10:30",
       "DAYS_OF_WEEK":["Monday","Tuesday","Wednesday","Thursday","Friday"]}
a=generate_strategy_code("m", {**full,"signal_type":"orb"})
b=generate_strategy_code("m", probe)
la=[l for l in a.split("\n") if l.strip() and not l.startswith("#")]
lb=[l for l in b.split("\n") if l.strip() and not l.startswith("#")]
import difflib
print("\n".join(list(difflib.unified_diff(lb,la,lineterm="",n=0))[:60]))
