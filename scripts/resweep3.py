import json, urllib.request, time
def get(p):
    with urllib.request.urlopen("http://127.0.0.1:8000"+p,timeout=60) as r: return json.loads(r.read().decode())
def post(p,d):
    req=urllib.request.Request("http://127.0.0.1:8000"+p,data=json.dumps(d).encode(),headers={"Content-Type":"application/json"})
    with urllib.request.urlopen(req,timeout=120) as r: return json.loads(r.read().decode() or "{}")
plan=json.load(open("data/sweep_plan.json",encoding="utf-8"))
here=["wt_orb_pcs_35d","lib_0dte_35orb_pcs","lib_0dte_call_orb_high","ira_orb_pcs_30_60"]
steps=[p for p in plan if p["strategy_id"] in here]
steps.sort(key=lambda p: here.index(p["strategy_id"]))
strategies={s["strategy_id"]:s for s in get("/api/strategies")}
for it in steps:
    sid=it["strategy_id"]; uuid=strategies[sid]["id"]
    r=post("/api/sweeps",{"name":f"{sid} | {it['param']} (post-fix)","strategy_ids":[uuid],"sweep_mode":"grid",
      "objective_metric":"total_pnl","objective_direction":"maximize","budget_pct":100,"overwrite_existing":True,
      "grid_params":{it["param"]:{"values":it["values"]}}})
    print(sid,"->",r,flush=True)
    if "batch_id" not in r: continue
    nb=r["batch_id"]; t0=time.time(); last=None
    while time.time()-t0<1800:
        time.sleep(20); p=get(f"/api/sweeps/{nb}/progress"); cur=(p.get("completed_count"),p.get("failed_count"),p.get("status"))
        if cur!=last: print("   ",round(time.time()-t0),cur,flush=True); last=cur
        if p.get("status") in ("completed","failed","cancelled"): break
    body=get(f"/api/runs?batch_id={nb}")
    for run in body.get("runs",[]):
        print("   run",run["id"],"trades",run.get("trade_count"),"pnl",run.get("total_pnl"),run.get("status"),flush=True)
print("ALLDONE")
