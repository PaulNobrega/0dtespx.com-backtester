import json, sqlite3, asyncio
from backend.starlark_gen import generate_strategy_code
from backend.config import get_settings
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient

c=sqlite3.connect("data/backtester.db")
app=json.loads(c.execute("SELECT params_json FROM backtest_runs WHERE id=125").fetchone()[0])

async def main():
    s=get_settings(); store=FernetCredentialStore(key_file=s.secret_key_file)
    cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=store)
    await cl.restore_session()
    for label, extra in (("no_pair", {}), ("time_pair", {"ORB_TIME_START":"09:31","ORB_TIME_END":"11:00"})):
        p=dict(app); p.pop("STRUCTURE",None)
        txt=generate_strategy_code("x", {**p,"STRUCTURE":"pcs","signal_type":"orb",**extra})
        v=await cl.validate_strategy(txt)
        wins=[l.strip() for l in txt.split("\n") if "between" in l][:2]
        print(label, "valid:", v.valid, "|", wins, "|", (getattr(v,'error','') or '')[:120])
        if v.valid:
            prev=await cl.preview_strategy(source=txt); h=prev.source_hash
            res=None
            for i in range(60):
                await asyncio.sleep(8)
                d=(await cl._request("GET","/strategies/preview/"+h+"/results")).json()
                res=d.get("results") or {}; days=res.get("days") or []
                if d.get("covered_days")==d.get("total_sessions"): break
            m=res.get("metrics") or {}
            print("   fills", sum(int(x.get("num_filled") or 0) for x in days), "nlv", m.get("ending_nlv"))
asyncio.run(main())
