p="backend/optimizers/manager.py"
b=open(p,"rb").read()
k=b.index(b"len(trades)")
print(repr(b[k-200:k+200]))
