import sqlite3
c=sqlite3.connect("data/backtester.db")
for r in c.execute("SELECT id,name,status FROM sweep_batches ORDER BY id DESC LIMIT 5"): print(tuple(r))
