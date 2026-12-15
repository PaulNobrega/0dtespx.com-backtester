import sqlite3, json, asyncio
from backend.config import get_settings
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient

c=sqlite3.connect("data/backtester.db")
full=json.loads(c.execute("SELECT params_json FROM backtest_runs WHERE id=125").fetchone()[0])
# Copy the app row but make the entry window overlap the ORB range.
p=dict(full); p["ENTRY_TIME_START"]="10:15"; p["ENTRY_TIME_END"]="10:30"

async def main():
    from backend.starlark_gen import generate_strategy_code
    txt=generate_strategy_code("x", {**p,"signal_type":"orb"})
    s=get_settings(); store=FernetCredentialStore(key_file=s.secret_key_file)
    cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=store)
    await cl.restore_session()
    prev=await cl.preview_strategy(source=txt); h=prev.source_hash
    res=None
    for i in range(70):
        await asyncio.sleep(8)
        d=(await cl._request("GET","/strategies/preview/"+h+"/results")).json()
        res=d.get("results") or {}; days=res.get("days") or []
        if d.get("covered_days")==d.get("total_sessions"): break
    m=res.get("metrics") or {}
    print("overlapping-window variant: fills", sum(int(x.get('num_filled') or 0) for x in days), "nlv", m.get("ending_nlv"))

asyncio.run(main())
