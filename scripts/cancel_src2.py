import io
p="backend/optimizers/manager.py"
src=io.open(p,encoding="utf-8",newline="").read()
i=src.index("async def cancel_sweep")
print(src[i:i+1200].replace("\r\r",""))
