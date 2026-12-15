import json, urllib.request, sqlite3
def get(u):
    with urllib.request.urlopen("http://127.0.0.1:8000"+u,timeout=60) as r: return json.loads(r.read().decode())
# Which strategies produced zero fills?
c=sqlite3.connect("data/backtester.db"); c.row_factory=sqlite3.Row
z=[r["strategy_id"] for r in c.execute("""
  SELECT r.strategy_id FROM backtest_runs r
  WHERE r.status='completed' AND (r.total_pnl IS NULL OR r.trade_count IS NULL OR r.trade_count=0)
  GROUP BY r.strategy_id""")]
print("zero-fill strategies:", len(z))
print([s for s in z if "orb" in s])
print("all:", z[:30])
