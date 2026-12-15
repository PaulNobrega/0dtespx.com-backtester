import json, sqlite3
c=sqlite3.connect("data/backtester.db")
for sid in ("ira_ccs_orb_sell","wt_orb_pcs_35d","ira_orb_ccs_30_60","ira_orb_pcs_30_60","ira_pcs_orb_buy","lib_0dte_35orb_pcs","orb_down_put_debit"):
    st,cfgj=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
    p=json.loads(cfgj)
    keys=[k for k in ("ENTRY_TIME_START","ENTRY_TIME_END","ORB_FIRST_BAR","ORB_RANGE_END","ORB_TIME_START","ORB_TIME_END","ORB_PADDING_PCT","ORB_DIRECTION") if k in p]
    print(f"{sid:24s}", {k:p[k] for k in keys})
