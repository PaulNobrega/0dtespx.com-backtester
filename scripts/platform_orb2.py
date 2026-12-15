import asyncio, json
from backend.config import get_settings
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient
async def main():
    s=get_settings(); cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=FernetCredentialStore(key_file=s.secret_key_file))
    await cl.restore_session()
    src=(await cl._request("GET","/strategies/6d7f7ed6-d4ad-4ef5-b426-f145d9fdfb56/source")).json()
    code=src.get("source") or ""
    lines=code.split("\n")
    print("LEN",len(lines))
    for i,l in enumerate(lines):
        if "RANGE_END" in l or "def _track" in l or "orb_high" in l or "RANGE_START" in l or "FIRST_BAR" in l or "f_bar" in l:
            print(i,l[:130])
asyncio.run(main())
