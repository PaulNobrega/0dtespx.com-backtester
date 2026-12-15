import sqlite3, json, asyncio
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db"); c.row_factory=sqlite3.Row
row=c.execute("SELECT signal_type, signal_config_json FROM strategies WHERE strategy_id='ira_orb_pcs_30_60'").fetchone()
p=json.loads(row["signal_config_json"]); st=p.pop("STRUCTURE",None)
print("entry:", p.get("ENTRY_TIME_START"), "range_end:", p.get("ORB_RANGE_END"))
code=generate_strategy_code("i", {**p,"STRUCTURE":st or "pcs","signal_type":row["signal_type"]})
print([l.strip() for l in code.split("\n") if "ctx.between" in l][:2])
et=asyncio.run(__import__("backend.starlark_gen",fromlist=["_entry_window"])._entry_window({**p,"STRUCTURE":st or "pcs"}, __import__("backend.signals.entrymodels",fromlist=["get_model"]).get_model(row["signal_type"])))
print("_entry_window:", et)
