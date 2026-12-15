import json, sqlite3, urllib.request
c=sqlite3.connect("data/backtester.db")

def post(path, payload):
    req=urllib.request.Request("http://127.0.0.1:8000"+path, data=json.dumps(payload).encode(), headers={"Content-Type":"application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r: return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e: return e.code, json.loads(e.read().decode() or "{}")

st,cfg,code = (None,None,None)
rows=c.execute("SELECT strategy_id,signal_type,signal_config_json,starlark_code FROM strategies").fetchall()
zero=['gex_regime_iron_fly','ira_ccs_25_60_open','ira_orb_ccs_30_60','ira_orb_pcs_30_60','ira_pcs_momentum_buy','ira_pcs_orb_buy','iv_regime_switcher','lib_0dte_35orb_pcs','lib_0dte_call_orb_high','orb_down_put_debit','orb_iron_condor','orb_up_call_debit','put_debit_ma_crossover','wt_orb_pcs_35d']
bad=[]
for sid,stt,cfgj,_ in rows:
    if sid not in zero: continue
    p=json.loads(cfgj)
    r=post("/api/strategies/validate", {"starlark_code": "", "params": p})
    # endpoint expects a field; try source
    r2=post("/api/strategies/validate-definition", {"params": {"signal_type": stt, **p}})
    print(sid, r2)
    if r2[0]!=200: bad.append((sid,r2))
print("BAD:",bad)
