import sqlite3, json
c=sqlite3.connect("data/backtester.db")
def q(sql,_=()):
    return c.execute(sql,_).fetchall()
print("tables:", [r[0] for r in q("SELECT name FROM sqlite_master WHERE type='table'")])
print("strategies:", q("SELECT COUNT(*) FROM strategies")[0][0])
print("runs:", q("SELECT COUNT(*) FROM backtest_runs")[0][0])
try:
    rows=q("SELECT batch_id, COUNT(*), SUM(CASE WHEN status='completed' THEN 1 ELSE 0 END), SUM(CASE WHEN error IS NOT NULL AND error<>'' THEN 1 ELSE 0 END) FROM backtest_runs GROUP BY batch_id")
    print("batches:", len(rows))
    for b,n,done,err in rows: print("   ",b,"runs",n,"done",done,"err",err)
except Exception as e:
    print("runs group err", e)
print("sweeps table:", [r[0] for r in q("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE '%sweep%'")])
for r in q("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE '%sweep%'"):
    cols=[x[1] for x in q("PRAGMA table_info(%s)"%r[0])]
    print("  ",r[0],cols)
    print("   count", q("SELECT COUNT(*) FROM %s"%r[0])[0][0])
