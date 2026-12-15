import asyncio, json
from backend.config import get_settings
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient
async def main():
    s=get_settings(); cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=FernetCredentialStore(key_file=s.secret_key_file))
    await cl.restore_session()
    r=await cl._request("GET","/strategies")
    d=r.json()
    print(type(d), list(d)[:8] if isinstance(d,dict) else len(d))
    print(json.dumps(d)[:600])
asyncio.run(main())
