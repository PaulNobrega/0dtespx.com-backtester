import sqlite3, json, asyncio
from backend.config import get_settings
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient

c=sqlite3.connect("data/backtester.db"); c.row_factory=sqlite3.Row
r=c.execute("SELECT params_json, starlark_code FROM backtest_runs WHERE id=125").fetchone()
p=json.loads(r["params_json"]) if isinstance(r["params_json"],str) else r["params_json"]
print("stored param keys:", sorted(p))
async def main():
    s=get_settings(); store=FernetCredentialStore(key_file=s.secret_key_file)
    cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=store)
    await cl.restore_session()
    d=(await cl._request("GET", "/strategies/preview/"+json.loads(c.execute("SELECT raw_preview_response_json FROM backtest_runs WHERE id=125").fetchone()[0])["source_hash"]+"/results")).json()
    res=d.get("results") or {}; days=res.get("days") or []; m=res.get("metrics") or {}
    print("platform now: covered",d.get("covered_days"),"fills",sum(int(x.get('num_filled') or 0) for x in days),"nlv",m.get("ending_nlv"),"win",m.get("win_rate"))
    print("code identity same as stored params?", "ORB_RANGE_END" in r["starlark_code"])
asyncio.run(main())
