import asyncio, json, sqlite3
from backend.starlark_gen import generate_strategy_code
from backend.config import get_settings
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient

c=sqlite3.connect("data/backtester.db")
full=json.loads(c.execute("SELECT params_json FROM backtest_runs WHERE id=125").fetchone()[0])
# Variant A: keep the app's range end (10:30) but widen ORB gate to whole session.
base={**full,"signal_type":"orb"}
async def run(name, params):
    code_txt=generate_strategy_code(name, params)
    wins=[l.strip() for l in code_txt.split("\n") if "between" in l][:2]
    s=get_settings(); store=FernetCredentialStore(key_file=s.secret_key_file)
    cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=store)
    await cl.restore_session()
    prev=await cl.preview_strategy(source=code_txt); h=prev.source_hash
    res=None
    for i in range(60):
        await asyncio.sleep(8)
        d=(await cl._request("GET","/strategies/preview/"+h+"/results")).json()
        res=d.get("results") or {}; days=res.get("days") or []
        if d.get("covered_days")==d.get("total_sessions"): break
    print(f"{name}: {wins} fills={sum(int(x.get('num_filled') or 0) for x in days)} nlv={(res.get('metrics') or {}).get('ending_nlv')}")

asyncio.run(run("app_variant", base))
