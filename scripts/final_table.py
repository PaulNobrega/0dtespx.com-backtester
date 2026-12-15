import sqlite3, json
c=sqlite3.connect("data/backtester.db")
rows=c.execute("""
SELECT s.strategy_id, s.name, b.id, b.status,
       SUM(COALESCE(r.trade_count,0)), ROUND(SUM(COALESCE(r.total_pnl,0)),2), COUNT(r.id)
FROM strategies s
LEFT JOIN sweep_batches b ON b.id>=152 AND b.strategy_ids_json LIKE '%"'||s.strategy_id||'"%'
LEFT JOIN backtest_runs r ON r.batch_id=b.id
GROUP BY s.strategy_id, b.id ORDER BY s.strategy_id, b.id
""").fetchall()
for r in rows: print(r)
