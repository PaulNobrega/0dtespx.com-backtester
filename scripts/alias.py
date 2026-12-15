from backend.starlark_gen import _SIGNAL_ALIASES, _model_key
from backend.signals.entrymodels import ENTRY_MODELS
print("aliases:", _SIGNAL_ALIASES)
print("model keys:", list(ENTRY_MODELS))
import json
vals=sorted({e.get("signal_type") for e in json.load(open("strategies_import.json"))["strategies"]})
print("import signal_types:", vals)
for v in vals:
    print(f"  {v!r} -> {_model_key({'signal_type':v})}")
