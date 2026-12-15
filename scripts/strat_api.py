import json, urllib.request, sqlite3
with urllib.request.urlopen("http://127.0.0.1:8000/api/strategies", timeout=60) as r:
    st=json.loads(r.read().decode())
print(type(st), len(st))
print({k:st[0][k] for k in list(st[0])[:8]})
