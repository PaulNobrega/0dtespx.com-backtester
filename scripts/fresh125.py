import sqlite3, json, asyncio
from backend.config import get_settings
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient
c=sqlite3.connect("data/backtester.db")
stored=c.execute("SELECT starlark_code FROM backtest_runs WHERE id=125").fetchone()[0]
async def main():
    s=get_settings(); store=FernetCredentialStore(key_file=s.secret_key_file)
    cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=store)
    await cl.restore_session()
    code="\n".join(l for l in stored.split("\n") if not l.startswith("# Generated:"))
    prev=await cl.preview_strategy(source=code); full=prev.source_hash
    print("fresh hash", full[:16])
    for i in range(80):
        await asyncio.sleep(8)
        d=(await cl._request("GET", f"/strategies/preview/{full}/results")).json()
        res=d.get("results") or {}; days=res.get("days") or []
        if d.get("covered_days")==d.get("total_sessions"): break
    print("fills", sum(int(x.get('num_filled') or 0) for x in days), "nlv", (res.get('metrics') or {}).get('ending_nlv'))
asyncio.run(main())
