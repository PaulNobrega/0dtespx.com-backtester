import sqlite3, time
c=sqlite3.connect("data/backtester.db")
for r in c.execute("SELECT id,name,status,total_combinations,completed_count,failed_count FROM sweep_batches ORDER BY id DESC LIMIT 4"): print(tuple(r))
