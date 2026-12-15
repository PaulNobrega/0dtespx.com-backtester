import json, time, urllib.request

def get(p):
    with urllib.request.urlopen("http://127.0.0.1:8000"+p,timeout=90) as r: return json.loads(r.read().decode())
def post(p,d):
    req=urllib.request.Request("http://127.0.0.1:8000"+p,data=json.dumps(d).encode(),headers={"Content-Type":"application/json"})
    try:
        with urllib.request.urlopen(req,timeout=120) as r: return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e: return {"http_error":e.code,"detail":e.read().decode()[:300]}

plan=json.load(open("data/sweep_plan.json",encoding="utf-8"))
targets=["wt_orb_pcs_35d","ira_pcs_orb_buy","ira_orb_pcs_30_60","ira_orb_ccs_30_60","ira_ccs_25_60_open",
         "lib_0dte_35orb_pcs","lib_0dte_call_orb_high","orb_iron_condor","ira_pcs_momentum_buy",
         "iv_regime_switcher","gex_regime_iron_fly","price_vs_ma_trend_debit",
         "orb_up_call_debit","orb_down_put_debit","put_debit_ma_crossover","lib_4dte_pcs"]
strategies={s["strategy_id"]:s for s in get("/api/strategies")}
plans={p["strategy_id"]:p for p in plan}
sel=[t for t in targets if t in strategies]
print("queued",len(sel),flush=True)
for sid in sel:
    it=plans[sid]
    r=post("/api/sweeps",{"name":f"{sid} | {it['param']}","strategy_ids":[strategies[sid]["id"]],"sweep_mode":"grid",
        "objective_metric":"total_pnl","objective_direction":"maximize","budget_pct":100,"overwrite_existing":True,
        "grid_params":{it["param"]:{"values":it["values"]}}})
    print(sid,"->",r,flush=True)
print("QUEUED_ALL",flush=True)
