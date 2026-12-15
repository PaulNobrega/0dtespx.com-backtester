import asyncio, json, sqlite3, time
from backend.config import get_settings
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient
async def main():
    s=get_settings(); cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=FernetCredentialStore(key_file=s.secret_key_file))
    print("restore:", await cl.restore_session())
    h="x"
    for i in range(3):
        try:
            raw = await cl._request("GET","/strategies/preview?limit=3")
            print("LIST:", json.dumps(raw)[:400])
        except Exception as e:
            print("LIST ERR:", type(e).__name__, str(e)[:200])
        await asyncio.sleep(1)
asyncio.run(main())
