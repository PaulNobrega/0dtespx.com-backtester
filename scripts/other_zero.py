import json, sqlite3
c=sqlite3.connect("data/backtester.db")
for sid in ("put_debit_ma_crossover","iv_regime_switcher","gex_regime_iron_fly"):
    st,cfgj=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
    p=json.loads(cfgj)
    print("==",sid,"signal_type",st)
    print("  ",json.dumps(p,sort_keys=True)[:700])
