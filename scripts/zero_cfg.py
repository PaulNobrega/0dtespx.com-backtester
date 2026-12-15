import sqlite3, json
c=sqlite3.connect("data/backtester.db")
print("=== configs of zero-trade strategies ===")
ids=['gex_regime_iron_fly','ira_ccs_25_60_open','ira_orb_ccs_30_60','ira_orb_pcs_30_60','ira_pcs_momentum_buy','ira_pcs_orb_buy','iv_regime_switcher','lib_0dte_35orb_pcs','lib_0dte_call_orb_high','orb_down_put_debit','orb_iron_condor','orb_up_call_debit','put_debit_ma_crossover','wt_orb_pcs_35d']
for sid in ids:
    r=c.execute("SELECT name,signal_type,signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
    nm,st,cfg=r
    p=json.loads(cfg)
    keys=[k for k in ("STRUCTURE","DIRECTION","ENTRY_TIME_START","ENTRY_TIME_END","ORB_ENABLED","ORB_RANGE_END","MA_ENABLED","MA_LENGTH","VIX_ENABLED","VIX_MAX","GEX_ENABLED","IV_ENABLED","IV_RANK_MAX","EMA_ENABLED","RSI_ENABLED","MOMENTUM_ENABLED","EXIT_METHOD","USE_TRAILING_STOP","TIME_STOP_MINUTES","PROFIT_TARGET_PCT","STOP_LOSS_PCT","ENTRY_CONDITIONS_ENABLED","MAX_TRADES") if k in p]
    print(f"{sid:30s} st={st:14s} "+" ".join(f"{k}={p[k]!r}" for k in keys))
