import io, re
src=io.open("backend/starlark_gen.py",encoding="utf-8").read()
i=src.index('elif model_key == "orb":')
print(src[i:i+700])
