import sqlite3
c=sqlite3.connect("data/backtester.db"); c.row_factory=sqlite3.Row
for sid in ("wt_orb_pcs_35d","lib_0dte_35orb_pcs","ira_orb_pcs_30_60"):
    rows=list(c.execute("""SELECT r.id,r.batch_id,b.name,r.trade_count,r.total_pnl
                           FROM backtest_runs r JOIN sweep_batches b ON b.id=r.batch_id
                           WHERE r.strategy_id=? ORDER BY r.id DESC LIMIT 3""",(sid,)))
    print(sid)
    for r in rows: print("   ", dict(r))
