import asyncio, json, sqlite3
from backend.config import get_settings
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient
c=sqlite3.connect("data/backtester.db")
sid,nm,code=c.execute("SELECT strategy_id,name,starlark_code FROM strategies WHERE strategy_id='wt_orb_pcs_35d'").fetchone()
print(sid,nm)
async def main():
    s=get_settings(); cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=FernetCredentialStore(key_file=s.secret_key_file))
    await cl.restore_session()
    v=await cl.validate_strategy(code)
    print("valid:",v.valid,"|",(getattr(v,'error','') or '')[:200])
    if not v.valid or len(code)<500: print("code len",len(code)); return
    prev=await cl.preview_strategy(source=code); h=prev.source_hash
    res=None
    for i in range(60):
        await asyncio.sleep(8)
        d=(await cl._request("GET","/strategies/preview/"+h+"/results")).json()
        res=d.get("results") or {}; days=res.get("days") or []
        if d.get("covered_days")==d.get("total_sessions"): break
    m=res.get("metrics") or {}
    print("sessions",res.get("covered_days"),"/",res.get("total_sessions"),"fills",sum(int(x.get("num_filled") or 0) for x in days),"nlv",m.get("ending_nlv"))
asyncio.run(main())
