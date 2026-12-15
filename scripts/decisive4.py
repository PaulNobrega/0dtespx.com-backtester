import asyncio, json, sqlite3, time
from backend.config import get_settings
from backend.starlark_gen import generate_strategy_code
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient
c=sqlite3.connect("data/backtester.db")
sid,st,cfgj=c.execute("SELECT strategy_id,signal_type,signal_config_json FROM strategies WHERE strategy_id='wt_orb_pcs_35d'").fetchone()
base=dict(json.loads(cfgj)); base["signal_type"]=st
variants={
 "F_no_pad":{**base,"ORB_PADDING_PCT":0},
 "G_no_vix":{k:v for k,v in base.items() if k not in ("VIX_MIN","VIX_MAX")},
 "H_no_close_gate":{**base,"MOVE_FROM_TODAY_LOW":0.0},
}
async def main():
    s=get_settings(); cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=FernetCredentialStore(key_file=s.secret_key_file))
    await cl.restore_session()
    for label,p in variants.items():
        txt=generate_strategy_code(sid,p)
        gates=[l.strip() for l in txt.split("\n") if "ctx.between" in l]
        print(label,"|",[l.strip() for l in txt.split("\n") if "between" in l][:3], flush=True)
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
