import json, urllib.request
with urllib.request.urlopen("http://127.0.0.1:8000/api/sweeps/152/progress",timeout=60) as r: print(json.dumps(json.loads(r.read().decode()),indent=1))
with urllib.request.urlopen("http://127.0.0.1:8000/api/runs?batch_id=152",timeout=60) as r: print(json.dumps(json.loads(r.read().decode()),indent=1)[:800])
