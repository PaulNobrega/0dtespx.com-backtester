import asyncio, json, sqlite3, time
from backend.config import get_settings
from backend.starlark_gen import generate_strategy_code
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient
c=sqlite3.connect("data/backtester.db")
cases={
 "ira_orb_ccs_30_60:no_iv": {"IV_RANK_MAX":100},
 "ira_orb_ccs_30_60:no_vix": {"VIX_MAX":100},
 "ira_orb_ccs_30_60:no_iv_no_vix": {"IV_RANK_MAX":100,"VIX_MAX":100},
 "orb_up_call_debit:no_move": {"MOVE_FROM_TODAY_HIGH":0},
 "orb_down_put_debit:no_move": {"MOVE_FROM_TODAY_LOW":0},
}
async def run(sid,ov):
    st,cfgj=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
    p=dict(json.loads(cfgj)); p["signal_type"]=st; p.update(ov)
    txt=generate_strategy_code(sid,p)
    s=get_settings(); cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=FernetCredentialStore(key_file=s.secret_key_file))
    await cl.restore_session()
    gates=[l.strip() for l in txt.split("\n") if "if vix" in l or "ivr" in l or "drop <" in l or "rise <" in l]
    prev=await cl.preview_strategy(source=txt); h=prev.source_hash
    t0=time.time(); fills=None
    while time.time()-t0<650:
        await asyncio.sleep(8)
        d=(await cl._request("GET","/strategies/preview/"+h+"/results")).json()
        if d.get("covered_days")==d.get("total_sessions"):
            res=d.get("results") or {}
            fills=sum(int(x.get("num_filled") or 0) for x in (res.get("days") or [])); break
    print(f"{sid+' '+str(ov):52s} gates={gates} fills={fills}", flush=True)
async def main():
    for k,ov in cases.items():
        await run(k.split(":")[0], ov)
asyncio.run(main())
