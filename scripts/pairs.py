import asyncio, difflib
from backend.starlark_gen import generate_strategy_code
from backend.config import get_settings
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient

WITHOUT=None
async def run(label, p):
    txt=generate_strategy_code("x", p)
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
    return sum(int(x.get("num_filled") or 0) for x in days), (res.get("metrics") or {}).get("ending_nlv"), txt

async def main():
    win={"signal_type":"orb","STRUCTURE":"pcs","ORB_ENABLED":True,"SHORT_PUT_DELTA":0.35,
         "LONG_PUT_VALUE":5.0,"ORB_TIME_START":"09:31","ORB_TIME_END":"11:00",
         "DAYS_OF_WEEK":["Monday","Tuesday","Wednesday","Thursday","Friday"]}
    f,nlv,win_code=await run("with time pair (1970 expected)", win)
    print("time-pair:", f, nlv)

    nowin=dict(win); nowin.pop("ORB_TIME_START"); nowin.pop("ORB_TIME_END")
    f2,nlv2,c2=await run("no time pair (uses ORB_RANGE_END default 10:30?)", nowin)
    print("no-time-pair:", f2, nlv2)
    lb=[l for l in c2.split("\n") if not l.startswith("#")]
    la=[l for l in win_code.split("\n") if not l.startswith("#")]
    print("\n".join(list(difflib.unified_diff(lb,la,lineterm="",n=0))[:25]))
asyncio.run(main())
