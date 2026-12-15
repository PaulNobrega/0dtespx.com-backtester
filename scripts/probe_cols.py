import io, json, sqlite3, difflib
from backend.starlark_gen import generate_strategy_code
c=sqlite3.connect("data/backtester.db")
sid,nm,stored=c.execute("SELECT strategy_id,name,starlark_code FROM strategies WHERE strategies.strategy_id='wt_orb_pcs_35d'").fetchone() if False else c.execute("SELECT strategy_id,name,starlark_code FROM strategies WHERE strategy_id='wt_orb_pcs_35d'").fetchone()
p=json.loads(c.execute("SELECT params_json FROM strategies WHERE strategy_id='wt_orb_pcs_35d'").fetchone()[0]) if True else {}
print("has params_json:", bool(p))
