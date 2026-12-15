import json, time, urllib.request

def get(p):
    with urllib.request.urlopen("http://127.0.0.1:8000"+p,timeout=90) as r: return json.loads(r.read().decode())

PRETTY = {"wt_orb_pcs_35d","ira_pcs_orb_buy","ira_orb_pcs_30_60","ira_orb_ccs_30_60","ira_ccs_25_60_open",
 "lib_0dte_35orb_pcs","lib_0dte_call_orb_high","orb_iron_condor","ira_pcs_momentum_buy",
 "iv_regime_switcher","gex_regime_iron_fly","price_vs_ma_trend_debit","orb_up_call_debit",
 "orb_down_put_debit","put_debit_ma_crossover","lib_4dte_pcs"}

def summarize(batches):
    out=[]
    for b in batches:
        if not isinstance(b,dict) or b.get("id",0)<152: continue
        runs=get(f"/api/runs?batch_id={b['id']}").get("runs",[])
        def num(v):
            try: return float(v)
            except (TypeError, ValueError): return 0.0
        tc=sum(num(r.get("trade_count")) for r in runs)
        pnl=sum(num(r.get("total_pnl")) for r in runs)
        err=next((r.get("error_message") for r in runs if r.get("error_message")),"")
        out.append((b["id"],b.get("status"),len(runs),tc,round(pnl,2),str(err)[:60]))
    return out

t0=time.time(); last=None
while time.time()-t0 < 5400:
    time.sleep(60)
    try: batches=get("/api/sweeps?limit=200")
    except Exception as e:
        print("poll err",str(e)[:80],flush=True); continue
    rows=summarize(batches)
    running=[r for r in rows if r[1]=="running"]
    fin=[r for r in rows if r[1]!="running"]
    snap=(len(running),len(fin))
    if snap!=last:
        print("t+",round(time.time()-t0),"running",len(running),"finished",len(fin),flush=True); last=snap
    for r in rows:
        if r[1]!="running" and r not in getattr(summarize,'done',[]):
            pass
    if not running and len(fin)>=16: break
print("FINAL",flush=True)
for r in summarize(get("/api/sweeps?limit=200")):
    print("  batch %s %s runs=%s trades=%s pnl=%s %s"%r,flush=True)
