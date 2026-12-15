import asyncio, json, sqlite3
from backend.config import get_settings
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient

async def main():
    s=get_settings(); store=FernetCredentialStore(key_file=s.secret_key_file)
    cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=store)
    await cl.restore_session()
    c=sqlite3.connect("data/backtester.db")
    stored=c.execute("SELECT starlark_code FROM backtest_runs WHERE id=125").fetchone()[0]
    # Re-run the exact stored code twice to test platform-side determinism.
    for trial in (1,2):
        prev=await cl.preview_strategy(source=stored); h=prev.source_hash
        res=None
        for i in range(90):
            await asyncio.sleep(8)
            d=(await cl._request("GET","/strategies/preview/"+h+"/results")).json()
            res=d.get("results") or {}; days=res.get("days") or []
            if d.get("covered_days")==d.get("total_sessions"): break
        print(f"trial {trial}: fills={sum(int(x.get('num_filled') or 0) for x in days)} nlv={(res.get('metrics') or {}).get('ending_nlv')}")

asyncio.run(main())
