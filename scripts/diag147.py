import json, sqlite3, urllib.request
c=sqlite3.connect("data/backtester.db")
print("batch 147:", c.execute("SELECT id,name,status,error_message FROM sweep_batches WHERE id=147").fetchone())
with urllib.request.urlopen("http://127.0.0.1:8000/api/runs?batch_id=147", timeout=30) as r:
    print("runs raw:", r.read().decode()[:600])
