import sqlite3
c=sqlite3.connect("data/backtester.db")
for r in c.execute("SELECT id,batch_id,strategy_id,status,error_message FROM backtest_runs WHERE batch_id IN (102,103)"): print(tuple(r))
