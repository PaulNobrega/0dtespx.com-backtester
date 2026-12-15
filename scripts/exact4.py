b=open("backend/optimizers/manager.py","rb").read()
k=b.index(b"except asyncio.CancelledError:")
print(repr(b[k-60:k+240]))
