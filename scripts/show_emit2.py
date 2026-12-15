import io
src=io.open("backend/starlark_gen.py",encoding="utf-8",newline="").read()
k=src.index("_orb_window_end(p", src.index("_platform_clock"))
d=src.rindex("def ", 0, k)
print(repr(src[d:k+900]))
