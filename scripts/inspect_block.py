import io, re
path="backend/starlark_gen.py"
src=io.open(path,encoding="utf-8",newline="").read()
# Verify the emit block now produces correctly indented source lines.
i=src.index("else:")
j=src.index("lines += [", i)
k=src.index("]", j)
print(src[j:k][:420])
