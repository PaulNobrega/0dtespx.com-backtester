import asyncio, json, time
from backend.config import get_settings
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient
async def main():
    s=get_settings(); cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=FernetCredentialStore(key_file=s.secret_key_file))
    await cl.restore_session()
    src='''PLATFORM_ENTRY_WINDOW = {"start": "09:31", "end": "09:36"}
def build(ctx):
    return None
def on_tick(ctx):
    ctx.open_trade("p", build)
'''
    prev=await cl.preview_strategy(source=src); print("hash",prev.source_hash, flush=True)
    t0=time.time()
    for i in range(50):
        await asyncio.sleep(10)
        try:
            r=(await cl._request("GET","/strategies/preview/"+prev.source_hash+"/results")).json()
        except Exception as e:
            print("err",str(e)[:100],flush=True); continue
        print(round(time.time()-t0), r.get("covered_days"),"/",r.get("total_sessions"), r.get("exec_status"), flush=True)
        if r.get("covered_days")==r.get("total_sessions"): break
asyncio.run(main())
