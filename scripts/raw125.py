import sqlite3
c=sqlite3.connect("data/backtester.db")
rj=c.execute("SELECT raw_preview_response_json FROM backtest_runs WHERE id=125").fetchone()[0]
print(repr(rj)[:900])
