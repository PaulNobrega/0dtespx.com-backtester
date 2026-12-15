import json, sqlite3, asyncio
from backend.starlark_gen import generate_strategy_code
from backend.config import get_settings
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient

# Exactly what the importer/API does: canonicalise + signal_type.
c=sqlite3.connect("data/backtester.db")
app=json.loads(c.execute("SELECT params_json FROM backtest_runs WHERE id=125").fetchone()[0])

async def main():
    s=get_settings(); store=FernetCredentialStore(key_file=s.secret_key_file)
    cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=store)
    await cl.restore_session()
    for label, extra in (("time_pair", {"ORB_TIME_START":"09:31","ORB_TIME_END":"11:00"}),
                         ("no_pair", {})):
        p=dict(app); p.pop("STRUCTURE",None)
        txt=generate_strategy_code("x", {**p,"STRUCTURE":"pcs","signal_type":"orb",**extra})
        v=await cl.validate_strategy(txt)
        wins=[l.strip() for l in txt.split("\n") if "between" in l][:2]
        print(label, "valid:", v.valid, getattr(v,'error',None)[:150] if not v.valid else "", wins)
asyncio.run(main())
