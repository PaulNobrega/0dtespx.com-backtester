import io
src=io.open("backend/starlark_gen.py",encoding="utf-8",newline="").read()
k=src.index("_orb_window_end(p")
# find enclosing def
d=src.rindex("def ", 0, k)
print("ENclosing:", src[d:d+30])
print(repr(src[d:k+900]))
