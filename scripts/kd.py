import sqlite3, json
c=sqlite3.connect("data/backtester.db")
app=json.loads(c.execute("SELECT params_json FROM backtest_runs WHERE id=125").fetchone()[0])
probe={"signal_type":"orb","STRUCTURE":"pcs","ORB_ENABLED":True,"SHORT_PUT_DELTA":0.2,
       "LONG_PUT_VALUE":5.0,"ORB_TIME_START":"09:31","ORB_TIME_END":"10:30",
       "DAYS_OF_WEEK":["Monday","Tuesday","Wednesday","Thursday","Friday"]}
keys=sorted(set(app)|set(probe))
for k in keys:
    a,p=app.get(k),probe.get(k)
    if a!=p: print(f"{k:24} app={a!r:28} probe={p!r}")
