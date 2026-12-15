import json,urllib.request
def get(u):
    with urllib.request.urlopen("http://127.0.0.1:8000"+u,timeout=60) as r: return json.loads(r.read().decode())
b=get("/api/sweeps/102")
print({k:b.get(k) for k in ("status","total_combinations","completed_count","failed_count")})
for r in get("/api/runs?batch_id=102")["runs"]:
    print(r["id"], r["status"], "pnl", r["total_pnl"], "trades", r["trade_count"])
