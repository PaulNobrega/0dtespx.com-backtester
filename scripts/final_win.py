import sqlite3, json, asyncio
from backend.starlark_gen import generate_strategy_code
from backend.config import get_settings
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient

c=sqlite3.connect("data/backtester.db")
full=json.loads(c.execute("SELECT params_json FROM backtest_runs WHERE id=125").fetchone()[0])
code_txt=generate_strategy_code("x", {**full,"signal_type":"orb"})
print("windows:", [l.strip() for l in code_txt.split("\n") if "between" in l][:2])

async def main():
    s=get_settings(); store=FernetCredentialStore(key_file=s.secret_key_file)
    cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=store)
    await cl.restore_session()
    v=await cl.validate_strategy(code_txt); print("valid:", v.valid)
    prev=await cl.preview_strategy(source=code_txt); h=prev.source_hash
    for i in range(80):
        await asyncio.sleep(8)
        d=(await cl._request("GET", "/strategies/preview/"+h+"/results")).json()
        res=d.get("results") or {}; days=res.get("days") or []
        if d.get("covered_days")==d.get("total_sessions"): break
    print("fills", sum(int(x.get("num_filled") or 0) for x in days),
          "nlv", (res.get("metrics") or {}).get("ending_nlv"),
          "win", (res.get("metrics") or {}).get("win_rate"))

asyncio.run(main())
