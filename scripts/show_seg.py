import io
src=io.open("backend/starlark_gen.py",encoding="utf-8",newline="").read()
for pat in ("_orb_window_end(p","def _track_block","lines += ["):
    print(pat, src.count(pat))
i=src.index("def _track_block")
j=src.index("def ", i+5)
seg=src[i:j]
print("track_block len", len(seg))
k=seg.index("orb")
print(repr(seg[k-200:k+1200]))
