import json, sqlite3
c=sqlite3.connect("data/backtester.db")
with open("strategies_import.json",encoding="utf-8") as f: imp=json.load(f)
print(type(imp), (list(imp)[:5] if isinstance(imp,dict) else len(imp)))
e=(imp["strategies"] if isinstance(imp,dict) else imp)
for row in e[:3]: print("entry:", {k:row.get(k) for k in ("strategy_id","id","name","signal_type")})
for row in e:
    if row.get("strategy_id")=="wt_orb_pcs_35d" or row.get("id")=="wt_orb_pcs_35d":
        print("FOUND:", {k:v for k,v in row.items() if k!="parameters"})
print("--- DB rows: id vs strategy_id (first 5) ---")
for r in c.execute("SELECT id,name,strategy_id FROM strategies LIMIT 5"): print("  ",r)
print("--- any NULL id? ---", c.execute("SELECT COUNT(*) FROM strategies WHERE id IS NULL OR strategy_id IS NULL").fetchone()[0])
