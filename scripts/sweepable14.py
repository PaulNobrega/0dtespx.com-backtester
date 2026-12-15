import sqlite3, json
from backend.param_catalog import get_sweepable_params, ALL_PARAMS
c=sqlite3.connect("data/backtester.db")
print("existing batch names sample:", [r[0] for r in c.execute("SELECT DISTINCT name FROM sweep_batches LIMIT 5")])
ids=['wt_orb_pcs_35d','lib_0dte_35orb_pcs','lib_0dte_call_orb_high','ira_orb_pcs_30_60','ira_ccs_25_60_open','ira_orb_ccs_30_60','ira_pcs_momentum_buy','ira_pcs_orb_buy','iv_regime_switcher','orb_down_put_debit','orb_iron_condor','orb_up_call_debit','put_debit_ma_crossover','gex_regime_iron_fly']
for sid in ids:
    st=c.execute("SELECT signal_type FROM strategies WHERE strategy_id=?",(sid,)).fetchone()[0]
    sp=get_sweepable_params({**{"signal_type":st}})
    names=[s.get("name") if isinstance(s,dict) else s for s in sp] if isinstance(sp,list) else list(sp)
    print(f"{sid:28s} {st:10s} sweepable({len(names)}): {names[:9]}")
