import sqlite3, json
from backend.param_catalog import get_sweepable_params
sp=get_sweepable_params()
print("sweepable count", len(sp)); print(sorted(sp)[:60])
for k in ("ORB_RANGE_END","ENTRY_TIME_START","SHORT_PUT_DELTA","STOP_LOSS_PCT","PROFIT_TARGET_PCT","VIX_LEVEL_MAX","IV_RANK_MAX","GEX_ENABLED","MA_LENGTH","EMA_LENGTH"):
    print(k, sp.get(k))
