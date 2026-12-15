import json, sqlite3
c=sqlite3.connect("data/backtester.db")
c.execute("PRAGMA busy_timeout=5000")
c.execute("UPDATE sweep_batches SET status='cancelled' WHERE status IN ('running','queued','paused')")
c.commit()
print("forced batches:", c.execute("SELECT COUNT(*) FROM sweep_batches WHERE status='cancelled'").fetchone()[0])
print("running now:", c.execute("SELECT COUNT(*) FROM sweep_batches WHERE status='running'").fetchone()[0])
