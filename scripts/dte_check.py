import json, sqlite3
e=[x for x in json.load(open("strategies_import.json"))["strategies"] if x["strategy_id"]=="lib_4dte_pcs"][0]
print(json.dumps({k:v for k,v in e["parameters"].items() if "DTE" in k or "dte" in k}, indent=1))
c=sqlite3.connect("data/backtester.db")
for r in c.execute("SELECT id,batch_id,status,error_message FROM backtest_runs WHERE strategy_id='lib_4dte_pcs'"):
    print(tuple(r))
