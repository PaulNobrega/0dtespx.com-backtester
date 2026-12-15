import asyncio, json, sqlite3, time
from backend.config import get_settings
from backend.starlark_gen import generate_strategy_code
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient
c=sqlite3.connect("data/backtester.db")
sid,st,cfgj=c.execute("SELECT strategy_id,signal_type,signal_config_json FROM strategies WHERE strategy_id='wt_orb_pcs_35d'").fetchone()
p=dict(json.loads(cfgj)); p["signal_type"]=st
code=generate_strategy_code(sid,p)
async def main():
    s=get_settings(); cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=FernetCredentialStore(key_file=s.secret_key_file))
    await cl.restore_session()
    prev=await cl.preview_strategy(source=code); h=prev.source_hash
    print("hash",h, flush=True)
    for i in range(20):
        await asyncio.sleep(15)
        try:
            r=await cl._request("GET","/strategies/preview/"+h+"/results")
            d=r.json()
        except Exception as e:
            print("poll",i,type(e).__name__,str(e)[:120], flush=True); continue
        print("poll",i,json.dumps(d)[:300], flush=True)
        snap=d.get("snapshot") or {}
        if snap.get("covered_days")==snap.get("total_sessions"): break
asyncio.run(main())
