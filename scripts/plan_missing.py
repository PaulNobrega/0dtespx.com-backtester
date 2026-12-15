import json
plan=json.load(open("data/sweep_plan.json",encoding="utf-8"))
missing={"lib_0dte_call_orb_high","lib_4dte_pcs","lib_0dte_35orb_pcs","ira_orb_ccs_30_60","ira_orb_pcs_30_60","ira_pcs_orb_buy","ira_pcs_momentum_buy","ira_ccs_25_60_open","wt_orb_pcs_35d","iv_regime_switcher","orb_iron_condor","gex_regime_iron_fly","price_vs_ma_trend_debit","orb_down_put_debit","orb_up_call_debit","put_debit_ma_crossover"}
for p in plan:
    if p["strategy_id"] in missing:
        print(json.dumps(p))
