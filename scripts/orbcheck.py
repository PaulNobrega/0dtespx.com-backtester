import io
code=io.open(r"D:\PROGRAMMING\backtest0dtespx\data\probe.star.txt",encoding="utf-8").read() if False else ""
from backend.starlark_gen import generate_strategy_code
c=generate_strategy_code("o", {"signal_type":"orb","STRUCTURE":"pcs","SHORT_PUT_DELTA":0.2,"LONG_PUT_VALUE":5})
print("sets orb_high:", 'ctx.state["orb_high"]' in c)
print("reads orb_high:", 'state.get("orb_high")' in c)
for l in c.split("\n"):
    if "orb_high" in l or "orb_low" in l: print(l.strip())
