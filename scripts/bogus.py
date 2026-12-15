import json
from backend.starlark_gen import generate_strategy_code, materialise_defaults
p={"signal_type":"orb","STRUCTURE":"pcs","ORB_ENABLED":True,"SHORT_PUT_DELTA":0.35,
   "LONG_PUT_VALUE":5.0,"DAYS_OF_WEEK":["Monday","Tuesday","Wednesday","Thursday","Friday"]}
raw=materialise_defaults(p)
print("materialised ORB_RANGE_END:", raw.get("ORB_RANGE_END"))
print("materialised ENTRY_TIME_END:", raw.get("ENTRY_TIME_END"))
c=generate_strategy_code("x", p)
E=r'    if ctx.between\("09:31", "09:45"\)'
print("[track] between:", [l.strip() for l in c.split("\n") if "ctx.between" in l][:2])
print("[gate] between:", [l.strip() for l in c.split("\n") if "between" in l][1:2])
