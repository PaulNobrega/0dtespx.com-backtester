import sqlite3
c=sqlite3.connect("data/backtester.db")
for r in c.execute("SELECT id,name,status,completed_count,failed_count FROM sweep_batches ORDER BY id DESC LIMIT 6"): print(tuple(r))
