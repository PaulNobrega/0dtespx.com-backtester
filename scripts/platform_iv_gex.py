import asyncio, json
from backend.config import get_settings
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient
async def main():
    s=get_settings(); cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=FernetCredentialStore(key_file=s.secret_key_file))
    await cl.restore_session()
    ss=(await cl._request("GET","/strategies")).json()["strategies"]
    for s0 in ss:
        src=(await cl._request("GET","/strategies/"+s0["id"]+"/source")).json().get("source") or ""
        hits=[l.strip() for l in src.split("\n") if "iv_rank" in l or "ivRank" in l or "iv " in l.lower() and "ctx." in l.lower()]
        gex=[l.strip() for l in src.split("\n") if "gex" in l.lower()]
        if hits or gex:
            print("==",s0["title"],"| IV:",hits[:4],"| GEX:",gex[:4])
asyncio.run(main())
