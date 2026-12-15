import io
src=io.open("backend/starlark_gen.py",encoding="utf-8").read()
i=src.index('if model_key in ("orb", "orb_fade") and (p.get("ORB_RANGE_END") or p.get("ORB_TIME_END")):')
seg=src[i:i+900]
print(seg[:600])
