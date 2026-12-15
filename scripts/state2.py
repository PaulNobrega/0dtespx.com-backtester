import sqlite3
c=sqlite3.connect("data/backtester.db")
print("=== running batches ===")
for r in c.execute("SELECT id,name,sweep_mode,total_combinations,completed_count,skipped_count,failed_count,started_at,updated_at FROM sweep_batches WHERE status='running'"):
    print(" ",r)
print("=== cancelled ===")
for r in c.execute("SELECT id,name,total_combinations,completed_count FROM sweep_batches WHERE status='cancelled'"):
    print(" ",r)
print("=== failed runs ===")
for r in c.execute("SELECT id,strategy_id,substr(error_message,1,180) FROM backtest_runs WHERE status='failed'"):
    print(" ",r)
print("=== strategies w/o runs ===")
for r in c.execute("SELECT strategy_id,name FROM strategies WHERE strategy_id NOT IN (SELECT DISTINCT strategy_id FROM backtest_runs)"):
    print(" ",r)
print("=== zero-trade completed runs ===")
for r in c.execute("SELECT strategy_id,COUNT(*),MIN(total_pnl),MAX(total_pnl) FROM backtest_runs WHERE status='completed' AND (trade_count=0 OR trade_count IS NULL) GROUP BY strategy_id"):
    print(" ",r)
