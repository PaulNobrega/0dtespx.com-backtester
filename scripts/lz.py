import sqlite3, json
c=sqlite3.connect("data/backtester.db"); c.row_factory=sqlite3.Row
# newest runs for one of the still-zero strategies
for r in c.execute("""SELECT r.id,r.batch_id,r.status,r.trade_count,r.total_pnl,b.name
   FROM backtest_runs r JOIN sweep_batches b ON b.id=r.batch_id
   WHERE r.strategy_id='lib_0dte_35orb_pcs' ORDER BY r.id DESC LIMIT 4"""):
    print(dict(r))
