import asyncio, json, sqlite3, time
from backend.config import get_settings
from backend.starlark_gen import generate_strategy_code
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient
c=sqlite3.connect("data/backtester.db")
st,cfgj=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id='put_debit_ma_crossover'").fetchone()
p=dict(json.loads(cfgj)); p["signal_type"]=st
async def run(label, ov):
    pp=dict(p); pp.update(ov)
    code=generate_strategy_code("put_debit_ma_crossover", pp)
    s=get_settings(); cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=FernetCredentialStore(key_file=s.secret_key_file))
    await cl.restore_session()
    prev=await cl.preview_strategy(source=code)
    t0=time.time(); fills="timeout"
    while time.time()-t0<900:
        await asyncio.sleep(10)
        r=(await cl._request("GET","/strategies/preview/"+prev.source_hash+"/results")).json()
        if r.get("covered_days")==r.get("total_sessions"):
            res=r.get("results") or {}
            fills=sum(int(x.get("num_filled") or 0) for x in (res.get("days") or [])); break
    print(f"{label:20s} fills={fills}", flush=True)
async def main():
    await run("ema_on", {})
    await run("ema_off", {"EMA_ENABLED":False})
asyncio.run(main())
