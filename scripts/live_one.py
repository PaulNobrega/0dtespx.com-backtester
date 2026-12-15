import asyncio, json, sqlite3, time
from backend.config import get_settings
from backend.starlark_gen import generate_strategy_code
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient
c=sqlite3.connect("data/backtester.db")
sid,nm,st,cfgj=c.execute("SELECT strategy_id,name,signal_type,signal_config_json FROM strategies WHERE strategy_id='wt_orb_pcs_35d'").fetchone()
p=dict(json.loads(cfgj)); p["signal_type"]=st
code=generate_strategy_code(sid,p)
async def main():
    s=get_settings(); cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=FernetCredentialStore(key_file=s.secret_key_file))
    await cl.restore_session()
    t0=time.time(); prev=await cl.preview_strategy(source=code); h=prev.source_hash
    print("hash",h,"submit",round(time.time()-t0,1))
    while time.time()-t0 < 900:
        await asyncio.sleep(10)
        d=(await cl._request("GET","/strategies/preview/"+h+"/results")).json()
        snap=d.get("snapshot") or {}
        res=snap.get("results") or {}
        print(round(time.time()-t0),"cd",snap.get("covered_days"),"/",snap.get("total_sessions"),"status",snap.get("status"),"days",len(res.get("days") or []))
        if res.get("days") and snap.get("covered_days")==snap.get("total_sessions"):
            dd=res["days"]; m=res.get("metrics") or {}
            print("FILL",sum(int(x.get("num_filled") or 0) for x in dd),"nlv",m.get("ending_nlv"),"ret",m.get("total_return"))
            break
asyncio.run(main())
