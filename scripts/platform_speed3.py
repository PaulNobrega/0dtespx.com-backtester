import asyncio, json, time
from backend.config import get_settings
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient
async def main():
    s=get_settings(); cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=FernetCredentialStore(key_file=s.secret_key_file))
    await cl.restore_session()
    src='PLATFORM_ENTRY_WINDOW = {"start": "09:31", "end": "09:36"}\ndef build(ctx):\n    return None\ndef on_tick(ctx):\n    ctx.open_trade("p", build)\n'
    prev=await cl.preview_strategy(source=src); print("hash",prev.source_hash, flush=True)
    t0=time.time()
    for i in range(40):
        await asyncio.sleep(10)
        r=(await cl._request("GET","/strategies/preview/"+prev.source_hash+"/results")).json()
        if i%8==0 or r.get("covered_days")==r.get("total_sessions"):
            print(round(time.time()-t0), r.get("covered_days"),"/",r.get("total_sessions"), r.get("exec_status"), flush=True)
        if r.get("covered_days")==r.get("total_sessions"): break
asyncio.run(main())
