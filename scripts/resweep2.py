import json, sqlite3, time, urllib.request
def post(path,p):
    req=urllib.request.Request("http://127.0.0.1:8000"+path,data=json.dumps(p).encode(),headers={"Content-Type":"application/json"})
    try:
        with urllib.request.urlopen(req,timeout=120) as r: return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e: return {"http_error":e.code,"detail":e.read().decode()[:200]}
def get(p):
    with urllib.request.urlopen("http://127.0.0.1:8000"+p,timeout=60) as r: return json.loads(r.read().decode())
c=sqlite3.connect("data/backtester.db")
plan={
 "wt_orb_pcs_35d":("ORB_PADDING_PCT",[0.02,0.05,0.10]),
 "lib_0dte_35orb_pcs":("SHORT_PUT_DELTA",[0.30,0.35,0.40]),
 "lib_0dte_call_orb_high":("PROFIT_TARGET_PCT",[25,40,50]),
 "ira_orb_pcs_30_60":("SHORT_PUT_DELTA",[0.25,0.30,0.35]),
}
for sid,(param,vals) in plan.items():
    r=post("/api/sweeps",{"name":f"{sid} | {param} (post-fix)","strategy_ids":[sid],"sweep_mode":"grid",
      "objective_metric":"total_pnl","objective_direction":"maximize","budget_pct":100,
      "overwrite_existing":True,"grid_params":{param:{"values":vals}}})
    print(sid,"->",r, flush=True)
    if "batch_id" not in r: continue
    nb=r["batch_id"]; t0=time.time(); last=None
    while time.time()-t0<1800:
        time.sleep(20)
        p=get(f"/api/sweeps/{nb}/progress"); cur=(p.get("completed_count"),p.get("failed_count"),p.get("status"))
        if cur!=last: print("   ",round(time.time()-t0),cur,flush=True); last=cur
        if p.get("status") in ("completed","failed","cancelled"): break
    for run in get(f"/api/runs?batch_id={nb}"):
        print("   run",run["id"],"trades",run.get("trade_count"),"pnl",run.get("total_pnl"),run.get("status"),flush=True)
print("ALLDONE")
