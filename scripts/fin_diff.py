import json, sqlite3, difflib
from backend.starlark_gen import generate_strategy_code, materialise_defaults

c=sqlite3.connect("data/backtester.db")
full=json.dumps(json.loads(c.execute("SELECT params_json FROM backtest_runs WHERE id=125").fetchone()[0]), sort_keys=True)
mine={"signal_type":"orb","STRUCTURE":"pcs","ORB_ENABLED":True,"SHORT_PUT_DELTA":0.35,
      "LONG_PUT_VALUE":5.0,"ORB_TIME_START":"09:31","ORB_TIME_END":"11:00",
      "DAYS_OF_WEEK":["Monday","Tuesday","Wednesday","Thursday","Friday"]}
a=generate_strategy_code("x", {**json.loads(full),"signal_type":"orb"})
b=generate_strategy_code("x", mine)
la=[l for l in a.split("\n") if not l.startswith("#")]
lb=[l for l in b.split("\n") if not l.startswith("#")]
print("\n".join(list(difflib.unified_diff(lb,la,lineterm="",n=0))[:40]))
