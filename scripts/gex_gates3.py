import json, sqlite3
c=sqlite3.connect("data/backtester.db")
for sid in ("gex_short_strangle","gex_flip_regime_strangle","gex_regime_iron_fly","orb_short_call_0dte","lib_4dte_pcs"):
    r=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
    if not r: print(sid,"MISSING"); continue
    st,cfgj=r
    p=json.loads(cfgj)
    print(f"{sid:24s} gex={p.get('GEX_ENABLED')} min={p.get('GEX_MIN')} callwall={p.get('GEX_FROM_CALL_WALL_PCT')} putwall={p.get('GEX_FROM_PUT_WALL_PCT')} flip={p.get('GEX_FROM_FLIP_PCT')} struct={p.get('STRUCTURE')} ema={p.get('EMA_PRICE_MODE')} sma={p.get('SMA_PRICE_MODE')}")
