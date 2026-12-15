import json, sqlite3
from backend.starlark_gen import _pct, normalise_params, _FRACTION_UNSCALED
for v in (1.0, 0.01, 0.3):
    try: print("pct_frac(%.4f)=%.6f"%(v,_pct_frac(v)))
    except Exception as e: print("no _pct_frac",e)
    print("  _pct=%.6f"%_pct(v))
print("unscaled set:",sorted(_FRACTION_UNSCALED))
