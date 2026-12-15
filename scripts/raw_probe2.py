import asyncio, json
from backend.config import get_settings
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient
async def main():
    s=get_settings(); cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=FernetCredentialStore(key_file=s.secret_key_file))
    await cl.restore_session()
    for path in ("/strategies/previews","/strategies/preview","/user/previews","/strategies"):
        try:
            r=await cl._request("GET",path)
            print(path,"OK",json.dumps(r)[:300])
        except Exception as e:
            print(path,"ERR",str(e)[:160])
asyncio.run(main())
