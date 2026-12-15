import sqlite3, json, asyncio
from backend.starlark_gen import generate_strategy_code
from backend.config import get_settings
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient
c=sqlite3.connect("data/backtester.db")
full=json.loads(c.execute("SELECT params_json FROM backtest_runs WHERE id=125").fetchone()[0])
code=generate_strategy_code("x", {**full,"signal_type":"orb"})
for l in code.split("\n"):
    if "between" in l or "ORB_RANGE_END =" in l or "ENTRY_TIME_START = " in l:
        print(l.strip())
async def main():
    s=get_settings(); store=FernetCredentialStore(key_file=s.secret_key_file)
    cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=store)
    await cl.restore_session()
    v=await cl.validate_strategy(code); print("valid:", v.valid, (v.errors or [""])[0][:120] if not v.valid else "")
asyncio.run(main())
