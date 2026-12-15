import sqlite3
c=sqlite3.connect("data/backtester.db"); c.row_factory=sqlite3.Row
have={r[0] for r in c.execute("SELECT DISTINCT strategy_id FROM backtest_runs WHERE total_pnl IS NOT NULL")}
tot=c.execute("select count(*) from strategies").fetchone()[0]
print("with metrics:",len(have),"/",tot)
scored=[r["strategy_id"] for r in c.execute("""SELECT strategy_id FROM backtest_runs
   WHERE status='completed' AND COALESCE(trade_count,0)>0 GROUP BY strategy_id""")]
print("strategies that actually traded:", len(scored))
zero=[r["strategy_id"] for r in c.execute("""SELECT strategy_id FROM backtest_runs
   WHERE status='completed' GROUP BY strategy_id HAVING COALESCE(MAX(trade_count),0)=0""")]
print("still zero trades:", len(zero)); print(zero)
