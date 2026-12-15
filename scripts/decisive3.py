import asyncio, json, sqlite3, time
from backend.config import get_settings
from backend.starlark_gen import generate_strategy_code
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient
c=sqlite3.connect("data/backtester.db")
def gen(sid, extra=None):
    st,cfgj=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
    p=dict(json.loads(cfgj)); p["signal_type"]=st
    if extra: p.update(extra)
    return generate_strategy_code(sid,p)
async def main():
    s=get_settings(); cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=6,credential_store=FernetCredentialStore(key_file=s.secret_key_file))
    await cl.restore_session()
    cases={
      "A_as_is":("ira_pcs_orb_buy",None),
      "B_time_start_only":("ira_pcs_orb_buy",{"ORB_TIME_START":"09:31"}),
      "C_time_end_1100":("ira_pcs_orb_buy",{"ORB_TIME_START":"09:31","ORB_TIME_END":"11:00"}),
      "D_range_end_1100":("ira_pcs_orb_buy",{"ORB_RANGE_END":"11:00"}),
      "E_working_fade":("orb_fade_credit_spread",{"ORB_FADE_PCT":40,"ORB_FADE_BEFORE":"11:00","ORB_RANGE_END":"10:30"}),
    }
    for label,(sid,extra) in cases.items():
        txt=gen(sid,extra)
        g=[l.strip() for l in txt.split("\n") if "between" in l and "not ctx.between" in l]
        print("  ",label,"|",g, flush=True)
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
asyncio.run(main())
