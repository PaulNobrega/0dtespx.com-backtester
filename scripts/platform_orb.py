import asyncio, json
from backend.config import get_settings
from packages.zerodtespx_api.dtespx_client import FernetCredentialStore, DteSpxClient
async def main():
    s=get_settings(); cl=DteSpxClient(base_url=s.api_base_url,timeout=90.0,max_retries=1,concurrency=2,credential_store=FernetCredentialStore(key_file=s.secret_key_file))
    await cl.restore_session()
    st=(await cl._request("GET","/strategies")).json()["strategies"]
    print("count",len(st))
    for s0 in st:
        if "orb" in (s0.get("title") or "").lower() or "ORB" in (s0.get("title") or ""):
            print("==",s0["id"],s0["title"])
            try:
                src=(await cl._request("GET","/strategies/"+s0["id"]+"/source")).json()
                code=src.get("source") or src.get("starlark_code") or src.get("code") or ""
                print("   len",len(code))
                hits=[l.strip() for l in code.split("\n") if "between" in l or "orb_hi" in l or "orb_high" in l]
                print("   ",hits[:9])
            except Exception as e:
                print("   src err",str(e)[:120])
            break
asyncio.run(main())
