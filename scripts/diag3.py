import asyncio, json, sqlite3, time
from backend.config import get_settings
from backend.starlark_gen import generate_strategy_code
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient
c=sqlite3.connect("data/backtester.db")
async def main():
    s=get_settings(); cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=FernetCredentialStore(key_file=s.secret_key_file))
    await cl.restore_session()
    for sid in ("ira_orb_ccs_30_60","orb_up_call_debit","orb_down_put_debit"):
        st,cfgj=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
        p=dict(json.loads(cfgj)); p["signal_type"]=st
        txt=generate_strategy_code(sid,p)
        print("==",sid)
        print("   cfg:",json.dumps({k:v for k,v in p.items() if k in ("DIRECTION","PROFIT_TARGET_PCT","STOP_LOSS_PCT","SHORT_PUT_DELTA","SHORT_CALL_DELTA","VIX_MAX","IV_RANK_MAX","ORB_DIRECTION","ORB_PADDING_PCT","ENTRY_TIME_START","ENTRY_TIME_END","ORB_RANGE_END","STRUCTURE")},sort_keys=True))
        for l in txt.split("\n"):
            s0=l.strip()
            if s0.startswith(("DIRECTION","PROFIT_TARGET_PCT","STOP_LOSS_PCT","VIX_MAX","IV_RANK_MAX")) or "if vix" in s0 or "iv_rank" in s0.lower() or "fade" in s0 or "pad = spx" in s0 or "streak" in s0 or "ctx.cmp(drop" in s0 or "fade(" in s0:
                print("   ",s0[:110])
        prev=await cl.preview_strategy(source=txt); h=prev.source_hash
        t0=time.time()
        while time.time()-t0<600:
            await asyncio.sleep(8)
            d=(await cl._request("GET","/strategies/preview/"+h+"/results")).json()
            if d.get("covered_days")==d.get("total_sessions"): break
        res=d.get("results") or {}
        m=res.get("metrics") or {}
        print("   FILLS",sum(int(x.get("num_filled") or 0) for x in (res.get("days") or [])),"nlv",m.get("ending_nlv"), flush=True)
asyncio.run(main())
