import asyncio, json, sqlite3, time
from backend.config import get_settings
from backend.starlark_gen import generate_strategy_code
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient
c=sqlite3.connect("data/backtester.db")
cases={
 "up:no_move": ("orb_up_call_debit", {"MOVE_FROM_TODAY_HIGH":0}),
 "up:move_0.01": ("orb_up_call_debit", {"MOVE_FROM_TODAY_HIGH":0.01}),
 "down:no_move": ("orb_down_put_debit", {"MOVE_FROM_TODAY_LOW":0}),
 "gex:wide_wings": ("gex_regime_iron_fly", {"WING_WIDTH":25}),
 "lib4dte:now": ("lib_4dte_pcs", {}),
}
async def main():
    s=get_settings(); cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=FernetCredentialStore(key_file=s.secret_key_file))
    await cl.restore_session()
    for label,(sid,ov) in cases.items():
        st,cfgj=c.execute("SELECT signal_type,signal_config_json FROM strategies WHERE strategy_id=?",(sid,)).fetchone()
        p=dict(json.loads(cfgj)); p["signal_type"]=st; p.update(ov)
        txt=generate_strategy_code(sid,p)
        prev=await cl.preview_strategy(source=txt); h=prev.source_hash
        t0=time.time(); fills="?"
        while time.time()-t0<780:
            await asyncio.sleep(9)
            r=(await cl._request("GET","/strategies/preview/"+h+"/results")).json()
            if r.get("covered_days")==r.get("total_sessions"):
                res=r.get("results") or {}
                fills=sum(int(x.get("num_filled") or 0) for x in (res.get("days") or [])); break
        print(f"{label:16s} fills={fills}", flush=True)
asyncio.run(main())
