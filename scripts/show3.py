import io
src=io.open("backend/starlark_gen.py",encoding="utf-8").read()
i=src.index('elif model_key == "orb":')
j=src.index("lines += [", i)
print(src[i:j])
