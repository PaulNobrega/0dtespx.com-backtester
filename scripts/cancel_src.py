import io
p="backend/optimizers/manager.py"
src=io.open(p,encoding="utf-8",newline="").read()
k=src.index("async def cancel_sweep")
print(repr(src[k:k+700]))
