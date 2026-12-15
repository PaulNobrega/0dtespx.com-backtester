import sqlite3, json
from backend.starlark_gen import _model_key
c=sqlite3.connect("data/backtester.db"); c.row_factory=sqlite3.Row
row=c.execute("SELECT signal_type, signal_config_json FROM strategies WHERE strategy_id='ira_orb_pcs_30_60'").fetchone()
print("stored signal_type:", repr(row["signal_type"]))
print("_model_key with SIGNAL_TYPE only:", _model_key({}))
print("_model_key with stored value:", _model_key({"SIGNAL_TYPE":row["signal_type"]}))
print("_model_key with lowercase key:", _model_key({"signal_type":row["signal_type"]}))
