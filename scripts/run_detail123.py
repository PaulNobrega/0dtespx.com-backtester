import json, sqlite3
c=sqlite3.connect("data/backtester.db")
for rid in (123,124,125):
    p,rj=c.execute("SELECT params_json,raw_preview_response_json FROM backtest_runs WHERE id=?",(rid,)).fetchone()
    dd=json.loads(p)
    print("run",rid,"ORB_PADDING_PCT",dd.get("ORB_PADDING_PCT"),"ORB_TIME_END",dd.get("ORB_TIME_END"),"ORB_TIME_START",dd.get("ORB_TIME_START"),"ORB_RANGE_END",dd.get("ORB_RANGE_END"))
    try:
        r=json.loads(rj) if rj else {}
        snap=r.get("snapshot") or r
        res=snap.get("results") or {}
        days=res.get("days") or []
        print("   covered",snap.get("covered_days"),"/",snap.get("total_sessions"),"days",len(days),"fills",sum(int(d.get("num_filled") or 0) for d in days),"status",snap.get("status"),"total_return",(res.get("metrics") or {}).get("total_return"))
    except Exception as e:
        print("   raw err",e, str(rj)[:200])
