import asyncio, json, sqlite3, time
from backend.config import get_settings
from backend.starlark_gen import generate_strategy_code
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient
c=sqlite3.connect("data/backtester.db")
zero=['wt_orb_pcs_35d','ira_orb_pcs_30_60','ira_orb_ccs_30_60','ira_pcs_orb_buy','ira_ccs_25_60_open','lib_0dte_35orb_pcs','lib_0dte_call_orb_high','orb_up_call_debit','orb_down_put_debit','orb_iron_condor','ira_pcs_momentum_buy']
async def main():
    s=get_settings(); cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=FernetCredentialStore(key_file=s.secret_key_file))
    await cl.restore_session()
    for sid in zero:
        st,cfgj=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
        p=dict(json.loads(cfgj)); p["signal_type"]=st
        txt=generate_strategy_code(sid,p)
        g=[l.strip() for l in txt.split("\n") if "not ctx.between" in l]
        v=await cl.validate_strategy(txt)
        prev=await cl.preview_strategy(source=txt); h=prev.source_hash
        t0=time.time(); fills=None
        while time.time()-t0<700:
            await asyncio.sleep(8)
            d=(await cl._request("GET","/strategies/preview/"+h+"/results")).json()
            if d.get("covered_days")==d.get("total_sessions"):
                res=d.get("results") or {}
                fills=sum(int(x.get("num_filled") or 0) for x in (res.get("days") or []))
                break
        print(f"{sid:22s} valid={v.valid} {g[:1]} fills={fills}", flush=True)
asyncio.run(main())
