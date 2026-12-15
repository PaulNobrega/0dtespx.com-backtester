import io
src=io.open("backend/starlark_gen.py",encoding="utf-8",newline="").read()
k=src.index('if _orb_window_end(')
print("--- emit call site 1 ---")
print(repr(src[k-900:k+700]))
