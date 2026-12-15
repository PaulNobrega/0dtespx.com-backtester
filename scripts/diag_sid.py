import json, sqlite3
c=sqlite3.connect("data/backtester.db")
print("row:", c.execute("SELECT strategy_id,name,signal_type FROM strategies WHERE name LIKE '%35-Delta%'").fetchall())
