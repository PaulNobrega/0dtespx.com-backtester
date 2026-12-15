import asyncio, json, sqlite3, time
from backend.config import get_settings
from backend.starlark_gen import generate_strategy_code
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient
c=sqlite3.connect("data/backtester.db")
sid,st,cfgj=c.execute("SELECT strategy_id,signal_type,signal_config_json FROM strategies WHERE strategy_id='wt_orb_pcs_35d'").fetchone()
base=dict(json.loads(cfgj)); base["signal_type"]=st
variants={
 "A_stored_as_is":{},
 "B_timing_removed":{"ORB_TIME_START":None,"ORB_TIME_END":None},
 "C_time_variant":{"ORB_TIME_START":"09:31","ORB_TIME_END":"11:00"},
}
async def main():
    s=get_settings(); cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=1,credential_store=FernetCredentialStore(key_file=s.secret_key_file))
    await cl.restore_session()
    for label,extra in variants.items():
        p={**base,**extra}
        txt=generate_strategy_code(sid,p)
        tw=[l.strip() for l in txt.split("\n") if "ctx.between" in l]
        pad=[l.strip() for l in txt.split("\n") if "pad = spx" in l]
        v=await cl.validate_strategy(txt)
        prev=await cl.preview_strategy(source=txt); h=prev.source_hash
        fills=None
        t0=time.time()
        while time.time()-t0<700:
            await asyncio.sleep(8)
            d=(await cl._request("GET","/strategies/preview/"+h+"/results")).json()
            snap=d if isinstance(d,dict) else {}
            if snap.get("covered_days")==snap.get("total_sessions"):
                res=snap.get("results") or {}
                fills=sum(int(x.get("num_filled") or 0) for x in (res.get("days") or []))
                break
        print(f"{label:20s} valid={v.valid} fills={fills} {tw} {pad}", flush=True)
asyncio.run(main())
