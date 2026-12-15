import io
src=io.open("backend/optimizers/manager.py",encoding="utf-8",newline="").read()
k=src.index("count the money movements")
print(repr(src[k-260:k+320]))
