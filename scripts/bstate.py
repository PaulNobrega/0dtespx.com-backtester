import sqlite3, json
c=sqlite3.connect("data/backtester.db")
print("--- running/queued batches ---")
for r in c.execute("SELECT id,name,total_combinations,completed_count,failed_count,started_at,updated_at,substr(error_message,1,120) FROM sweep_batches WHERE id>=152 ORDER BY id"):
    print(r)
