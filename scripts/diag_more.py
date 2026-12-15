import asyncio, json, sqlite3, time
from backend.config import get_settings
from backend.starlark_gen import generate_strategy_code
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient
c=sqlite3.connect("data/backtester.db")
cases={
 "gex:both_put": ("gex_regime_iron_fly", {"DIRECTION":"put"}),
 "gex:both_call": ("gex_regime_iron_fly", {"DIRECTION":"call"}),
 "iv:no_ivmin": ("iv_regime_switcher", {"IV_RANK_MIN":0}),
 "iv:wide": ("iv_regime_switcher", {"IV_RANK_MIN":0,"IV_RANK_MAX":100}),
 "trend:no_ema": ("put_debit_ma_crossover", {"EMA_ENABLED":False}),
}
async def main():
    s=get_settings(); cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=FernetCredentialStore(key_file=s.secret_key_file))
    await cl.restore_session()
    for label,(sid,ov) in cases.items():
        st,cfgj=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
        p=dict(json.loads(cfgj)); p["signal_type"]=st; p.update(ov)
        txt=generate_strategy_code(sid,p)
        d=[l for l in txt.split("\n") if l.startswith("DIRECTION")]
        prev=await cl.preview_strategy(source=txt); h=prev.source_hash
        t0=time.time(); fills=None
        while time.time()-t0<700:
            await asyncio.sleep(9)
            r=(await cl._request("GET","/strategies/preview/"+h+"/results")).json()
            if r.get("covered_days")==r.get("total_sessions"):
                res=r.get("results") or {}
                fills=sum(int(x.get("num_filled") or 0) for x in (res.get("days") or [])); break
        print(f"{label:18s} {d} fills={fills}", flush=True)
asyncio.run(main())
