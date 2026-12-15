import json, urllib.request
def post(p,d):
    req=urllib.request.Request("http://127.0.0.1:8000"+p,data=json.dumps(d).encode(),headers={"Content-Type":"application/json"})
    try:
        with urllib.request.urlopen(req,timeout=60) as r: return r.status, r.read().decode()[:300]
    except urllib.error.HTTPError as e: return e.code, e.read().decode()[:300]
print("cancel 166:", post("/api/sweeps/166/control", {"action":"cancel"}))
