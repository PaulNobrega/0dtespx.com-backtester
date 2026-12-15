import sqlite3, json
c=sqlite3.connect("data/backtester.db")
rows=c.execute("SELECT id,strategy_id,raw_preview_response_json FROM backtest_runs WHERE batch_id IN (152,156) AND status='completed' AND raw_preview_response_json IS NOT NULL LIMIT 3").fetchall()
for rid,sid,raw in rows:
    d=json.loads(raw)
    days=(d.get("snapshot") or d).get("results",{}).get("days") or []
    print(rid,sid,"raw keys:",list(d)[:5],"days:",len(days),"example day:",days[0] if days else None)
