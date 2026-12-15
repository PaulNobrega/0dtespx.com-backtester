import io
src=io.open("backend/starlark_gen.py",encoding="utf-8",newline="").read()
i=src.index("Dual-range ORB")
print(repr(src[i:i+1200]))
