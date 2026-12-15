import asyncio, json, sqlite3
from backend.config import get_settings
from backend.starlark_gen import generate_strategy_code
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient

c=sqlite3.connect("data/backtester.db"); c.row_factory=sqlite3.Row
row=c.execute("SELECT signal_type, signal_config_json FROM strategies WHERE strategy_id='lib_0dte_35orb_pcs'").fetchone()
p=json.loads(row["signal_config_json"])
code=generate_strategy_code("lib", {**p,"signal_type":row["signal_type"]})

async def main():
    s=get_settings(); store=FernetCredentialStore(key_file=s.secret_key_file)
    cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=store)
    await cl.restore_session()
    v=await cl.validate_strategy(code); print("valid:",v.valid)
    prev=await cl.preview_strategy(source=code); full=prev.source_hash
    for i in range(70):
        await asyncio.sleep(8)
        d=(await cl._request("GET", f"/strategies/preview/{full}/results")).json()
        res=d.get("results") or {}; days=res.get("days") or []; m=res.get("metrics") or {}
        if i%6==0: print(i,"cov",d.get("covered_days"),"fills",sum(int(x.get('num_filled') or 0) for x in days),"nlv",m.get("ending_nlv"),flush=True)
        if d.get("covered_days")==d.get("total_sessions"): break
    print("FINAL fills", sum(int(x.get('num_filled') or 0) for x in days), "nlv", m.get("ending_nlv"))

asyncio.run(main())
