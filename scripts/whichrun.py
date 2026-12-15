import json, urllib.request
for b in json.loads(urllib.request.urlopen("http://127.0.0.1:8000/api/sweeps?limit=200").read()):
    if isinstance(b,dict) and b.get("id",0)>=152 and b.get("status")=="running":
        print("running",b["id"],b.get("name"))
        p=json.loads(urllib.request.urlopen(f"http://127.0.0.1:8000/api/sweeps/{b['id']}/progress").read())
        print("   ",p)
