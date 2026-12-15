import asyncio
from backend.starlark_gen import generate_strategy_code
from backend.config import get_settings
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient

async def run(label, rng_end, entry_start, entry_end):
    txt=generate_strategy_code("x", {"signal_type":"orb","STRUCTURE":"pcs","ORB_ENABLED":True,
        "SHORT_PUT_DELTA":0.3,"LONG_PUT_VALUE":5.0,"ORB_RANGE_END":rng_end,
        "ENTRY_TIME_START":entry_start,"ENTRY_TIME_END":entry_end,
        "DAYS_OF_WEEK":["Monday","Tuesday","Wednesday","Thursday","Friday"]})
    wins=[l.strip() for l in txt.split("\n") if "PLATFORM_ENTRY_WINDOW" in l or ("between" in l and "return" not in l)][:2]
    s=get_settings(); store=FernetCredentialStore(key_file=s.secret_key_file)
    cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=store)
    await cl.restore_session()
    prev=await cl.preview_strategy(source=txt); h=prev.source_hash
    res=None
    for i in range(60):
        await asyncio.sleep(8)
        d=(await cl._request("GET","/strategies/preview/"+h+"/results")).json()
        res=d.get("results") or {}; days=res.get("days") or []
        if d.get("covered_days")==d.get("total_sessions"): break
    m=res.get("metrics") or {}
    print(f"{label}: {wins} fills={sum(int(x.get('num_filled') or 0) for x in days)} nlv={m.get('ending_nlv')}")

async def main():
    await run("range_1030_entry_1100", "10:30","11:00","11:05")
    await run("range_1030_entry_1015", "10:30","10:15","10:30")
asyncio.run(main())
