import json, urllib.request
rows=[]
for b in json.loads(urllib.request.urlopen("http://127.0.0.1:8000/api/sweeps?limit=200").read()):
    if not isinstance(b,dict) or b.get("id",0)<152: continue
    runs=json.loads(urllib.request.urlopen(f"http://127.0.0.1:8000/api/runs?batch_id={b['id']}").read()).get("runs",[])
    def n(v):
        try: return float(v)
        except: return 0.0
    sid=b.get("strategy_ids_json"); sid=sid[0] if isinstance(sid,list) and sid else (sid or "?")
    rows.append((b["id"],sid,b.get("status"),len(runs),sum(n(r.get("trade_count")) for r in runs),round(sum(n(r.get("total_pnl")) for r in runs),2)))
rows.sort()
for r in rows: print(f"b{r[0]} {str(r[1])[:26]:26s} {r[2]:9s} runs={r[3]} trades={int(r[4])} pnl={r[5]}")
