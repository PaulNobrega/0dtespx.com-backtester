p="backend/optimizers/manager.py"
b=open(p,"rb").read()
k=b.index(b"No per-session rows were injected")
print(repr(b[k-30:k+400]))
