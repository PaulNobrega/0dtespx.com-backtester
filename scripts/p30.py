import sqlite3, json
c=sqlite3.connect("data/backtester.db"); c.row_factory=sqlite3.Row
row=c.execute("SELECT signal_config_json FROM strategies WHERE strategy_id='ira_orb_pcs_30_60'").fetchone()
p=json.loads(row["signal_config_json"])
print(json.dumps(p, indent=1))
