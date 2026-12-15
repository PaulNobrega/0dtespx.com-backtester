import json, sqlite3
c=sqlite3.connect("data/backtester.db")
print([r[1] for r in c.execute("SELECT * FROM strategies LIMIT 0").description])
rows=c.execute("SELECT strategy_id, name FROM strategies ORDER BY strategy_id").fetchall()
print(len(rows),"strategies")
for sid,nm in rows:
    if "orb" in nm.lower() or "orb" in sid.lower(): print("  ",sid,"|",nm)
