import asyncio, json
from backend.config import get_settings
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient
async def main():
    s=get_settings(); cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=FernetCredentialStore(key_file=s.secret_key_file))
    await cl.restore_session()
    src=(await cl._request("GET","/strategies/6d7f7ed6-d4ad-4ef5-b426-f145d9fdfb56/source")).json()
    code=src.get("source") or ""
    lines=code.split("\n")
    print("\n".join(f"{i}: {lines[i]}" for i in range(605,633)))
    print("---- other strategies titles ----")
    for s0 in (await cl._request("GET","/strategies")).json()["strategies"]:
        print(" ",s0["title"])
asyncio.run(main())
