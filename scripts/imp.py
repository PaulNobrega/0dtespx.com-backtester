import json
entries=json.load(open("strategies_import.json",encoding="utf-8"))["strategies"]
e=[x for x in entries if x["strategy_id"]=="whisper_orb_pcs_35d_1100"][0]
print(json.dumps(e["parameters"], indent=0))
w=[x for x in entries if "35" in (x.get("name") or "") and "ORB" in (x.get("name") or "").upper()]
for r in w: print(r["strategy_id"], "ENTRY", r["parameters"].get("ENTRY_TIME_START"), "ORB_END", r["parameters"].get("ORB_RANGE_END"))
