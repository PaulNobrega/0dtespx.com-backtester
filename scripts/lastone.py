import json, urllib.request, sqlite3
def post(p,payload):
    req=urllib.request.Request("http://127.0.0.1:8000"+p,data=json.dumps(payload).encode(),headers={"Content-Type":"application/json"},method="POST")
    with urllib.request.urlopen(req,timeout=60) as r: return json.loads(r.read().decode())
c=sqlite3.connect("data/backtester.db")
row=c.execute("SELECT id FROM strategies WHERE strategy_id='price_vs_ma_trend_debit'").fetchone()
made=post("/api/sweeps",{"name":"price_vs_ma_trend_debit | SHORT_CALL_DELTA","strategy_ids":[row[0]],
 "sweep_mode":"grid","objective_metric":"total_pnl","objective_direction":"maximize","budget_pct":100,
 "concurrency":1,"overwrite_existing":True,"grid_params":{"SHORT_CALL_DELTA":{"values":[0.10,0.15,0.20]}}})
print("batch", made.get("batch_id"))
