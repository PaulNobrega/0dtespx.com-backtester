import asyncio, json
from backend.config import get_settings
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient
async def main():
    s=get_settings(); cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=FernetCredentialStore(key_file=s.secret_key_file))
    await cl.restore_session()
    ss=(await cl._request("GET","/strategies")).json()["strategies"]
    for s0 in ss:
        if "MAX ORB" not in (s0.get("title") or ""): continue
        src=(await cl._request("GET","/strategies/"+s0["id"]+"/source")).json()
        code=src.get("source") or ""
        lines=code.split("\n")
        print("=====",s0["title"],"len",len(lines))
        for i,l in enumerate(lines):
            if any(k in l for k in ("RANGE","FIRST_BAR","between","OPEN_RANGE","PAD","range_high","range_low")):
                print("  ",i,l.strip()[:120])
        break
asyncio.run(main())
