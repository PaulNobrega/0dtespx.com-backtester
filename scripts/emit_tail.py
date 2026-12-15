import io
src=io.open("backend/starlark_gen.py",encoding="utf-8",newline="").read()
k=src.index('range_end = _orb_window_end(p, model)')
print(repr(src[k:k+700]))
