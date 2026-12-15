import asyncio, json, sqlite3, urllib.request

CON=sqlite3.connect("data/backtester.db"); CON.row_factory=sqlite3.Row
plan={p["strategy_id"]:p for p in json.load(open("data/sweep_plan.json",encoding="utf-8"))}

def post(p,payload):
    req=urllib.request.Request("http://127.0.0.1:8000"+p,data=json.dumps(payload).encode(),
        headers={"Content-Type":"application/json"},method="POST")
    with urllib.request.urlopen(req,timeout=60) as r: return json.loads(r.read().decode())
def get(u):
    with urllib.request.urlopen("http://127.0.0.1:8000"+u,timeout=60) as r: return json.loads(r.read().decode())

# Strategies whose runs all show zero fills.
rows=list(CON.execute("""SELECT strategy_id, MAX(trade_count) tc FROM backtest_runs
                        WHERE status='completed' GROUP BY strategy_id HAVING (MAX(tc)=0 OR MAX(tc) IS NULL)"""))
targets=[r["strategy_id"] for r in rows]
print("re-running:", len(targets), targets)

for sid in targets:
    row=CON.execute("SELECT id FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
    item=plan[sid]
    made=post("/api/sweeps",{"name":f"{sid} fixed-orb","strategy_ids":[row["id"]],"sweep_mode":"grid",
      "objective_metric":"total_pnl","objective_direction":"maximize","budget_pct":100,"concurrency":1,
      "overwrite_existing":True,"grid_params":{item["param"]:{"values":item["values"]}}})
    b=made.get("batch_id")
    while True:
        await_ok=False
        import time; time.sleep(5)
        pr=get(f"/api/sweeps/{b}/progress")
        if pr.get("status") in ("completed","failed","cancelled"): break
    rs=get(f"/api/runs?batch_id={b}")["runs"]
    scored=[(r["trade_count"], r["total_pnl"]) for r in rs if r["status"]=="completed"]
    print(" ", sid, pr["status"], scored[:3], flush=True)
