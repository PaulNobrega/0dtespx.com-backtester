import sqlite3, json
from backend.starlark_gen import _model_key, get_model, materialise_defaults
c=sqlite3.connect("data/backtester.db"); c.row_factory=sqlite3.Row
row=c.execute("SELECT signal_type, signal_config_json FROM strategies WHERE strategy_id='ira_orb_pcs_30_60'").fetchone()
p=json.loads(row["signal_config_json"])
print("signal:", row["signal_type"], "-> model_key:", _model_key(p))
m=get_model(_model_key(p))
print("defaults ORB_FIRST_BAR:", m.defaults.get("ORB_FIRST_BAR"), "| ENTRY_TIME_START:", p.get("ENTRY_TIME_START"))
raw=materialise_defaults({**p,"signal_type":row["signal_type"]})
print("materialised ENTRY_TIME_START:", raw.get("ENTRY_TIME_START"), "| ORB_FIRST_BAR:", raw.get("ORB_FIRST_BAR"))
