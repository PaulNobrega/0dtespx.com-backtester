import json, sqlite3
from backend.starlark_gen import generate_strategy_code
from backend.config import get_settings
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient
c=sqlite3.connect("data/backtester.db")
row=c.execute("SELECT strategy_id,params_json FROM backtest_runs WHERE batch_id=166 LIMIT 1").fetchone()
print("run row:",row)
sid="put_debit_ma_crossover"
st,cfgj=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
p=dict(json.loads(cfgj)); p["signal_type"]=st; p["SHORT_PUT_DELTA"]=0.1
code=generate_strategy_code(sid,p)
print("short_put",[l.strip() for l in code.split("\n") if "find_strike_by_delta(\"put\"" in l][:2])
