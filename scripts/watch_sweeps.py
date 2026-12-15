import json, time, urllib.request
def get(p):
    with urllib.request.urlopen("http://127.0.0.1:8000"+p,timeout=90) as r: return json.loads(r.read().decode())
t0=time.time(); last=None
while time.time()-t0 < 3000:
    time.sleep(20)
    batches=get("/api/sweeps?limit=200")
    recent=[b for b in batches if isinstance(b,dict) and b.get("id",0)>=152]
    running=[b for b in recent if b.get("status")=="running"]
    done=[b for b in recent if b.get("status") in ("completed","failed","cancelled")]
    snap=(len(running),len(done),sorted(b["id"] for b in running))
    if snap!=last:
        print(round(time.time()-t0),"running",snap[0],"done",snap[1],"running_ids",snap[2],flush=True); last=snap
    if not running and done:
        break
print("=== summary ===",flush=True)
for b in recent:
    runs=get(f"/api/runs?batch_id={b['id']}")
    rs=runs.get("runs",[])
    tc=sum((r.get("trade_count") or 0) for r in rs)
    pnl=sum((r.get("total_pnl") or 0) for r in rs)
    err=next((r.get("error_message") for r in rs if r.get("error_message")),"")
    print(f"batch {b['id']} {b.get('status')} runs={len(rs)} trades={tc} pnl={pnl:.2f} {str(err)[:80]}",flush=True)
