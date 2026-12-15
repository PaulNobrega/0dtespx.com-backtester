import json, sqlite3
c=sqlite3.connect("data/backtester.db")
for sid in ("orb_up_call_debit","orb_down_put_debit","ira_pcs_orb_buy","orb_iron_condor"):
    p=json.loads(c.execute("SELECT signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()[0])
    print(sid, {k:p.get(k) for k in ("MOVE_FROM_TODAY_HIGH","MOVE_FROM_TODAY_LOW","MOVE_FROM_OPEN","ORB_PADDING_PCT","ORB_DIRECTION","PROFIT_TARGET_PCT","STOP_LOSS_PCT","DIRECTION")})
