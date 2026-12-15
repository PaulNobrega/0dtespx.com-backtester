import asyncio, json, sqlite3, time
from backend.config import get_settings
from backend.starlark_gen import generate_strategy_code
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient
c=sqlite3.connect("data/backtester.db")
st,cfgj=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id='wt_orb_pcs_35d'").fetchone()
base=dict(json.loads(cfgj)); base["signal_type"]=st
variants={
 "orig_pad_0.01": {},
 "pad_0.1_as_working": {"ORB_PADDING_PCT":0.1},
 "then_remove_vix": {"ORB_PADDING_PCT":0.1,"VIX_MIN":0,"VIX_MAX":100},
 "pad_0.1_plus_time_end": {"ORB_PADDING_PCT":0.1,"ORB_TIME_START":"09:31","ORB_TIME_END":"11:00"},
}
async def run(label, p):
    txt=generate_strategy_code("wt_orb_pcs_35d",p)
    pad=[l.strip() for l in txt.split("\n") if "pad = spx" in l]
    print(label,"|",pad, flush=True)
    s=get_settings(); cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=FernetCredentialStore(key_file=s.secret_key_file))
    await cl.restore_session()
    prev=await cl.preview_strategy(source=txt); h=prev.source_hash
    t0=time.time(); fills=None
    while time.time()-t0<600:
        await asyncio.sleep(8)
        d=(await cl._request("GET","/strategies/preview/"+h+"/results")).json()
        if d.get("covered_days")==d.get("total_sessions"):
            res=d.get("results") or {}
            fills=sum(int(x.get("num_filled") or 0) for x in (res.get("days") or []))
            break
    print("     fills",fills, flush=True)
async def main():
    for label,ov in variants.items():
        await run(label, {**base,**ov})
asyncio.run(main())
