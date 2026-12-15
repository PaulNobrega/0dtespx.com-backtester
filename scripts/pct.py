from backend.param_catalog import ALL_PARAMS
from backend.starlark_gen import _pct, normalise_params
for k in ("ORB_PADDING_PCT","ORB_FADE_PCT","LOWER_PADDING_PCT","UPPER_PADDING_PCT"):
    d=ALL_PARAMS[k]; print(k,"default",d.get("default"),"desc:",(d.get("description") or "")[:80])
print("_pct(0.1) =",_pct(0.1)," _pct(10) =",_pct(10))
print("normalise ORB_PADDING_PCT 0.05 ->", normalise_params({"ORB_PADDING_PCT":0.05})["ORB_PADDING_PCT"])
