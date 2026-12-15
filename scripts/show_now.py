import io
src=io.open("backend/starlark_gen.py",encoding="utf-8",newline="").read()
i=src.index('ctx.state["orb_high"] = None')
print(repr(src[i-700:i+700]))
