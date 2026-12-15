import io
src=io.open("backend/starlark_gen.py",encoding="utf-8",newline="").read()
k=src.index('range_end = _orb_window_end(p, model)')
seg=src[k:k+1400]
print(repr(seg[600:1400]))
