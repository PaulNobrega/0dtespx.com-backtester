import json, time, urllib.request
def get(p):
    with urllib.request.urlopen("http://127.0.0.1:8000"+p,timeout=90) as r: return json.loads(r.read().decode())
def post(p,d):
    req=urllib.request.Request("http://127.0.0.1:8000"+p,data=json.dumps(d).encode(),headers={"Content-Type":"application/json"})
    with urllib.request.urlopen(req,timeout=120) as r: return json.loads(r.read().decode() or "{}")

st={s["strategy_id"]:s for s in get("/api/strategies")}
sid="wt_orb_pcs_35d"
r=post("/api/sweeps",{"name":f"{sid} | SHORT_PUT_DELTA (equity fix)","strategy_ids":[st[sid]["id"]],
  "sweep_mode":"grid","objective_metric":"total_pnl","objective_direction":"maximize","budget_pct":100,
  "overwrite_existing":True,"grid_params":{"SHORT_PUT_DELTA":{"values":[0.2]}}})
print("created",r,flush=True)
bid=r["batch_id"]
t0=time.time()
while time.time()-t0<1500:
    time.sleep(20)
    p=get(f"/api/sweeps/{bid}/progress")
    print(round(time.time()-t0),p.get("status"),p.get("completed"),flush=True)
    if p.get("status") in ("completed","failed","cancelled"): break
runs=get(f"/api/runs?batch_id={bid}")["runs"]
for run in runs:
    print("RUN",run["id"],"trades",run.get("trade_count"),"pnl",run.get("total_pnl"),flush=True)
d=get(f"/api/runs/{runs[0]['id']}") if runs else {}
curve=d.get("equity_curve")
print("equity_curve points:", len(curve) if curve else None, flush=True)
print("first 3:", curve[:3] if curve else None, flush=True)
print("last 2:", curve[-2:] if curve else None, flush=True)
