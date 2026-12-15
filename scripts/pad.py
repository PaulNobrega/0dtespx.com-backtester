from backend.param_catalog import ALL_PARAMS
for k in ("ORB_PADDING_PCT","ORB_FADE_PCT","ORB_HIGH_PCT"):
    d=ALL_PARAMS[k]; print(k, {x:d.get(x) for x in ("label","default","min_value","max_value","step","description")})
import json
entries=json.load(open("strategies_import.json"))["strategies"]
from collections import Counter
c=Counter(e["parameters"].get("ORB_PADDING_PCT") for e in entries if "ORB_PADDING_PCT" in (e.get("parameters") or {}))
print("ORB_PADDING_PCT values used:", c)
