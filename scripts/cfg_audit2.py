import json, sqlite3
c=sqlite3.connect("data/backtester.db")
for sid in ("price_vs_ma_trend_debit","put_debit_ma_crossover","call_debit_ma_crossover","ira_pcs_trend_chaser","gex_short_straddle","gex_flip_regime_strangle","gex_regime_iron_fly","lib_4dte_pcs"):
    p=json.loads(c.execute("SELECT signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()[0])
    print(f"{sid:26s} struct={p.get('STRUCTURE'):20s} ema={p.get('EMA_ENABLED')}/{p.get('EMA_PRICE_MODE')} sma={p.get('SMA_ENABLED')}/{p.get('SMA_PRICE_MODE')} gex={p.get('GEX_ENABLED')}/{p.get('GEX_FROM_CALL_WALL_PCT')},{p.get('GEX_FROM_PUT_WALL_PCT')},{p.get('GEX_FROM_FLIP_PCT')} mov_high={p.get('MOVE_FROM_TODAY_HIGH')} dte={p.get('DTE')}")
