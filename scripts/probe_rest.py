import asyncio, json, sqlite3, time
from backend.config import get_settings
from backend.starlark_gen import generate_strategy_code
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient
c=sqlite3.connect("data/backtester.db")
async def run(sid,ov):
    st,cfgj=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
    p=dict(json.loads(cfgj)); p["signal_type"]=st; p.update(ov)
    txt=generate_strategy_code(sid,p)
    gates=[l.strip() for l in txt.split("\n") if "not ctx.between" in l or "drop <" in l or "rise <" in l]
    s=get_settings(); cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=FernetCredentialStore(key_file=s.secret_key_file))
    await cl.restore_session()
    prev=await cl.preview_strategy(source=txt); h=prev.source_hash
    t0=time.time(); status="timeout"; fills=None
    while time.time()-t0<750:
        await asyncio.sleep(9)
        d=(await cl._request("GET","/strategies/preview/"+h+"/results")).json()
        if d.get("covered_days")==d.get("total_sessions"):
            res=d.get("results") or {}
            fills=sum(int(x.get("num_filled") or 0) for x in (res.get("days") or [])); status="done"; break
    print(f"{sid+' '+str(ov):50s} {gates} fills={fills} {status}", flush=True)
async def main():
    await run("orb_up_call_debit",{})
    await run("orb_down_put_debit",{})
    await run("gex_regime_iron_fly",{})
    await run("iv_regime_switcher",{})
    await run("put_debit_ma_crossover",{})
asyncio.run(main())
