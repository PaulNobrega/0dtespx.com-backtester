import sqlite3, json
c=sqlite3.connect("data/backtester.db"); c.row_factory=sqlite3.Row
print("still zero:", [r["strategy_id"] for r in c.execute("""SELECT strategy_id FROM backtest_runs WHERE status='completed' GROUP BY strategy_id HAVING COALESCE(MAX(trade_count),0)=0""")])
# inspect the failing gex/dual strategy definitions
for sid in ("ira_ccs_orb_sell","gex_regime_iron_fly"):
    s=json.loads(c.execute("SELECT signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()["signal_config_json"])
    keys=[k for k in ("GEX_ENABLED","GEX_MIN","ENABLE_LOWER","ENABLE_UPPER","ORB_TIME_START","ORB_TIME_END","ORB_RANGE_END","EMA_ENABLED","SMA_ENABLED","LONG_CALL_METHOD","LONG_CALL_VALUE") if k in s]
    print(sid, {k:s[k] for k in keys})
