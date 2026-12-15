import sqlite3
c=sqlite3.connect("data/backtester.db")
print([r[0] for r in c.execute("SELECT * FROM strategies LIMIT 0").description])
