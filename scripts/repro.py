import asyncio
from backend.starlark_gen import generate_strategy_code
from backend.config import get_settings
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient

print("backend.main loaded?", end=" ")
txt=generate_strategy_code("wt_orb_pcs_35d", {"signal_type":"orb","STRUCTURE":"pcs","ORB_ENABLED":True,
  "SHORT_PUT_DELTA":0.35,"LONG_PUT_VALUE":5.0,"ORB_TIME_START":"09:31","ORB_TIME_END":"11:00",
  "DAYS_OF_WEEK":["Monday","Tuesday","Wednesday","Thursday","Friday"]})
print(txt.count("def on_tick"))

async def main():
    s=get_settings(); store=FernetCredentialStore(key_file=s.secret_key_file)
    cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=store)
    await cl.restore_session()
    v=await cl.validate_strategy(txt); print("valid", v.valid, (v.errors or [""])[0][:140])
    prev=await cl.preview_strategy(source=txt); h=prev.source_hash
    res=None
    for i in range(80):
        await asyncio.sleep(8)
        d=(await cl._request("GET","/strategies/preview/"+h+"/results")).json()
        res=d.get("results") or {}; days=res.get("days") or []
        if d.get("covered_days")==d.get("total_sessions"): break
    m=res.get("metrics") or {}
    print("FINAL fills", sum(int(x.get("num_filled") or 0) for x in days), "nlv", m.get("ending_nlv"), "win", m.get("win_rate"))
asyncio.run(main())
