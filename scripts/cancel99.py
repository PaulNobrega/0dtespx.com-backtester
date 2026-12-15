import json, urllib.request
def post(p,payload):
    req=urllib.request.Request("http://127.0.0.1:8000"+p,data=json.dumps(payload).encode(),headers={"Content-Type":"application/json"},method="POST")
    with urllib.request.urlopen(req,timeout=60) as r: return json.loads(r.read().decode())
print(post("/api/sweeps/99/control", {"action":"cancel"}))
