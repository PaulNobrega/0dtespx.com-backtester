import io
path="backend/starlark_gen.py"
src=io.open(path,encoding="utf-8",newline="").read()
i=src.index("    if ctx.between(\"%s\", \"%s\"):")
print(repr(src[i-160:i+560]))
