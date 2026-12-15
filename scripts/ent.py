import asyncio, json
from backend.starlark_gen import generate_strategy_code
from backend.config import get_settings
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient

BASE={"signal_type":"orb","STRUCTURE":"pcs","ORB_ENABLED":True,"SHORT_PUT_DELTA":0.2,
      "LONG_PUT_VALUE":5.0,"DAYS_OF_WEEK":["Monday","Tuesday","Wednesday","Thursday","Friday"]}

async def run(label, extra):
    txt=generate_strategy_code("x", {**BASE,**extra})
    wins=[l.strip() for l in txt.split("\n") if "PLATFORM_ENTRY_WINDOW" in l or ("between" in l)][:2]
    s=get_settings(); store=FernetCredentialStore(key_file=s.secret_key_file)
    cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=store)
    await cl.restore_session()
    v=await cl.validate_strategy(txt)
    prev=await cl.preview_strategy(source=txt); h=prev.source_hash
    res=None
    for i in range(60):
        await asyncio.sleep(8)
        d=(await cl._request("GET","/strategies/preview/"+h+"/results")).json()
        res=d.get("results") or {}; days=res.get("days") or []
        if d.get("covered_days")==d.get("total_sessions"): break
    m=res.get("metrics") or {}
    print(f"{label}: valid={v.valid} wins={wins} fills={sum(int(x.get('num_filled') or 0) for x in days)} nlv={m.get('ending_nlv')}")

async def main():
    await run("window_ends_at_entry", {"ORB_TIME_START":"09:31","ORB_TIME_END":"11:00","ENTRY_TIME_START":"10:45","ENTRY_TIME_END":"11:00"})
    await run("early_entry_wide_window", {"ORB_TIME_START":"09:31","ORB_TIME_END":"15:59","ENTRY_TIME_START":"10:45","ENTRY_TIME_END":"11:00"})

asyncio.run(main())
