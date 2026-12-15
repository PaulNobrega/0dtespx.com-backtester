from backend.starlark_gen import generate_strategy_code
base={"signal_type":"orb","STRUCTURE":"pcs","ORB_ENABLED":True,"SHORT_PUT_DELTA":0.35,
      "LONG_PUT_VALUE":5.0,"DAYS_OF_WEEK":["Monday","Tuesday","Wednesday","Thursday","Friday"]}
c=generate_strategy_code("x", dict(base))
i=c.index("def on_tick")
print(c[i:c.index("def on_order_filled", i)])
