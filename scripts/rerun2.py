import asyncio, json, sqlite3, time, urllib.request
CON=sqlite3.connect("data/backtester.db"); CON.row_factory=sqlite3.Row
plan={p["strategy_id"]:p for p in json.load(open("data/sweep_plan.json",encoding="utf-8"))}
def post(p,payload):
    req=urllib.request.Request("http://127.0.0.1:8000"+p,data=json.dumps(payload).encode(),
        headers={"Content-Type":"application/json"},method="POST")
    with urllib.request.urlopen(req,timeout=60) as r: return json.loads(r.read().decode())
def get(u):
    with urllib.request.urlopen("http://127.0.0.1:8000"+u,timeout=60) as r: return json.loads(r.read().decode())

rows=list(CON.execute("""SELECT strategy_id FROM backtest_runs
                         WHERE status='completed' GROUP BY strategy_id
                         HAVING COALESCE(MAX(trade_count),0)=0"""))
targets=[r["strategy_id"] for r in rows]
print("zero-fill strategies to re-run:", len(targets), flush=True)

for sid in targets:
    row=CON.execute("SELECT id FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
    item=plan[sid]
    made=post("/api/sweeps",{"name":f"{sid} orb-fixed","strategy_ids":[row["id"]],"sweep_mode":"grid",
      "objective_metric":"total_pnl","objective_direction":"maximize","budget_pct":100,"concurrency":1,
      "overwrite_existing":True,"grid_params":{item["param"]:{"values":item["values"]}}})
    b=made.get("batch_id")
    while True:
        time.sleep(5)
        pr=get(f"/api/sweeps/{b}/progress")
        if pr.get("status") in ("completed","failed","cancelled"): break
    rs=get(f"/api/runs?batch_id={b}")["runs"]
    scored=[(r["trade_count"], round(float(r["total_pnl"]),2)) for r in rs if r["status"]=="completed"]
    print(" ", sid, pr["status"], scored[:3], flush=True)
print("done")
