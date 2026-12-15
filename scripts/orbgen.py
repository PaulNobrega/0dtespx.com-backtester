from backend.starlark_gen import generate_strategy_code
e={"strategy_type":"orb","STRUCTURE":"pcs","ORB_ENABLED":True,"SHORT_PUT_DELTA":0.2,
   "LONG_PUT_VALUE":5.0,"ORB_TIME_START":"09:31","ORB_TIME_END":"10:30","DAYS_OF_WEEK":["Monday","Tuesday","Wednesday","Thursday","Friday"]}
code=generate_strategy_code("orb_probe", e)
i=code.index("def _track")
print(code[i:i+900])
print("---- on_tick entry gate ----")
j=code.index("def on_tick")
print(code[j:j+1400])
