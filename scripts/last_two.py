import json, urllib.request, time
def get(p):
    with urllib.request.urlopen("http://127.0.0.1:8000"+p,timeout=90) as r: return json.loads(r.read().decode())
def post(p,d):
    req=urllib.request.Request("http://127.0.0.1:8000"+p,data=json.dumps(d).encode(),headers={"Content-Type":"application/json"})
    with urllib.request.urlopen(req,timeout=120) as r: return json.loads(r.read().decode() or "{}")

st={s["strategy_id"]:s for s in get("/api/strategies")}
plan=json.load(open("data/sweep_plan.json",encoding="utf-8"))
pmap={p["strategy_id"]:p for p in plan}
for sid in ("put_debit_ma_crossover","lib_4dte_pcs"):
    it=pmap[sid]
    r=post("/api/sweeps",{"name":f"{sid} | {it['param']}","strategy_ids":[st[sid]["id"]],"sweep_mode":"grid",
        "objective_metric":"total_pnl","objective_direction":"maximize","budget_pct":100,"overwrite_existing":True,
        "grid_params":{it["param"]:{"values":it["values"]}}})
    print(sid,"->",r,flush=True)
