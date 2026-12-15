import json, urllib.request, sqlite3
with urllib.request.urlopen("http://127.0.0.1:8000/api/sweeps/168/progress",timeout=60) as r:
    print("progress:", json.loads(r.read().decode()))
with urllib.request.urlopen("http://127.0.0.1:8000/api/runs?batch_id=168",timeout=60) as r:
    body=json.loads(r.read().decode())
print("runs:", body.get("total"))
for run in body.get("runs",[]):
    print("  ", run["id"], run.get("status"), run.get("trade_count"), run.get("total_pnl"))
c=sqlite3.connect("data/backtester.db")
for row in c.execute("SELECT id,status,length(coalesce(equity_curve_json,'')),trade_count FROM backtest_runs WHERE batch_id=168"):
    print("db:", row)
