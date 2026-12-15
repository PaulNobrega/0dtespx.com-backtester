import io
src=io.open("backend/starlark_gen.py",encoding="utf-8").read()
i=src.index('elif model_key == "orb":')
seg=src[i:i+1400]
j=seg.index("lines += [")
print(seg[:j])
