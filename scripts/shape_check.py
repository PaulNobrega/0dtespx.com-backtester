# Replicate the JS logic in Python against the real stored series to prove the shape.
import sqlite3, json
c=sqlite3.connect("data/backtester.db")
raw=c.execute("SELECT equity_curve_json FROM backtest_runs WHERE batch_id=170").fetchone()[0]
curve=json.loads(raw)
first=float(curve[0]["nlv"])
ys=[round(float(d["nlv"])-first,2) for d in curve]
print("points:",len(ys),"first:",ys[0],"last:",ys[-1],"min:",min(ys),"max:",max(ys))
print("sample:",ys[:5],"...",ys[-5:])
# A fabricated sawtooth would repeat exactly; real data should not.
uniq=len(set(ys))
print("distinct values:",uniq,"of",len(ys))
