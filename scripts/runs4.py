import json, sqlite3
c=sqlite3.connect("data/backtester.db")
print("--- runs for the four ---")
for sid in ("lib_4dte_pcs","price_vs_ma_trend_debit","put_debit_ma_crossover","gex_regime_iron_fly"):
    for r in c.execute("SELECT id,batch_id,status,trade_count,total_pnl,substr(error_message,1,120) FROM backtest_runs WHERE strategy_id=? ORDER BY id DESC LIMIT 4",(sid,)):
        print(" ",sid,r)
print("--- strategy rows ---")
for r in c.execute("SELECT strategy_id,name,signal_type,substr(signal_config_json,1,120) FROM strategies WHERE strategy_id IN ('lib_4dte_pcs','price_vs_ma_trend_debit','put_debit_ma_crossover','gex_regime_iron_fly')"):
    print(" ",r)
