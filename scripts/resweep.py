import json, sqlite3, time, urllib.request, sys

def post(path, payload):
    req=urllib.request.Request("http://127.0.0.1:8000"+path, data=json.dumps(payload).encode(), headers={"Content-Type":"application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r: return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e: return {"http_error":e.code,"detail":e.read().decode()[:300]}

def get(path):
    with urllib.request.urlopen("http://127.0.0.1:8000"+path, timeout=60) as r: return json.loads(r.read().decode())

c=sqlite3.connect("data/backtester.db")
targets=['wt_orb_pcs_35d','lib_0dte_35orb_pcs','lib_0dte_call_orb_high','ira_orb_pcs_30_60']
for sid in targets:
    # pick the existing single-param grid for this strategy
    row=c.execute("SELECT id,grid_params_json,total_combinations FROM sweep_batches WHERE strategy_ids_json LIKE ? AND sweep_mode='grid' AND status='completed' ORDER BY id DESC LIMIT 1", ('%'+sid+'%',)).fetchone()
    if not row:
        print(sid,"NO BATCH"); continue
    bid, gpj, tot = row
    gp=json.loads(gpj)
    r=post("/api/sweeps", {"name": f"{sid} recheck", "strategy_ids":[sid], "sweep_mode":"grid",
        "objective_metric":"total_pnl","objective_direction":"maximize","budget_pct":100,
        "overwrite_existing":True,"grid_params":gp})
    print(sid,"POST ->",r, flush=True)
    if "batch_id" not in r: continue
    nb=r["batch_id"]
    t0=time.time(); last=None
    while time.time()-t0 < 1200:
        time.sleep(15)
        p=get(f"/api/sweeps/{nb}/progress")
        cur=(p.get("completed_count"),p.get("failed_count"),p.get("status"))
        if cur!=last: print("  ",round(time.time()-t0),cur, flush=True); last=cur
        if p.get("status") in ("completed","failed","cancelled"): break
    runs=get(f"/api/runs?batch_id={nb}")
    for run in runs:
        print("   run",run["id"],"trades",run.get("trade_count"),"pnl",run.get("total_pnl"),"status",run.get("status"), flush=True)
