import asyncio, json
from backend.starlark_gen import generate_strategy_code
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient
from backend.config import get_settings

CASES = {
 "wt_orb_pcs_35d": {"signal_type":"orb","STRUCTURE":"pcs","ORB_ENABLED":True,"SHORT_PUT_DELTA":0.2,
    "LONG_PUT_VALUE":5.0,"ORB_TIME_START":"09:31","ORB_TIME_END":"10:30",
    "DAYS_OF_WEEK":["Monday","Tuesday","Wednesday","Thursday","Friday"]},
}

async def main():
    s=get_settings(); store=FernetCredentialStore(key_file=s.secret_key_file)
    c=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=store)
    await c.restore_session()
    for name,p in CASES.items():
        code=generate_strategy_code(name,p)
        v=await c.validate_strategy(code)
        print(name, "valid:", v.valid, (v.errors or [""])[0][:160] if not v.valid else "")
        prev=await c.preview_strategy(source=code); full=prev.source_hash
        for i in range(90):
            await asyncio.sleep(8)
            d=(await c._request("GET", f"/strategies/preview/{full}/results")).json()
            res=d.get("results") or {}; days=res.get("days") or []; m=res.get("metrics") or {}
            if i%7==0:
                print("   ",i,"covered",d.get("covered_days"),"fills",sum(int(x.get('num_filled') or 0) for x in days),flush=True)
            if d.get("covered_days")==d.get("total_sessions"): break
        print("  FINAL fills", sum(int(x.get('num_filled') or 0) for x in days), "nlv", m.get("ending_nlv"))

asyncio.run(main())
