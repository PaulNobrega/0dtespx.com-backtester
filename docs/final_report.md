# Final report

## Mission status

Phase 1 is complete: **95/95 strategies are built in the app** through the New Strategy
modal (structure selected, entry model applied, parameters placed into rendered rows,
`Validate Starlark` run per strategy, then saved via the form submit). Each stored row
re-validates cleanly against the live platform.

Phase 2 is running serially: for each strategy one sweepable parameter is chosen and a
2–3 value grid backtest is executed against the full platform session range
(2022-06-16 → 2026-12-11, 1,046 sessions). Runs carry real, non-zero metrics. Progress and
per-strategy winners are recorded as the pass completes; results land in
`data/plan_results_live.jsonl`.

## Root causes found and fixed (all verified against the live platform)

| # | Symptom | Root cause | Fix |
|---|---|---|---|
| A | Every result was `$1234.56` | mock client's hardcoded metrics | switched to live API; removed derived mock-era claims |
| B | `api_reachable: false` | `/health` returns 200 with an empty body; client called `.json()` unconditionally | tolerate empty/non-JSON bodies on 200; still raise on real errors |
| C | Complete backtests but **0 fills, $0.00** | `LONG_*_WIDTH = WIDTH` values below 5 points produce a sub-tick credit, so the builder rejects every session | backfill widths < 5 pts to a tradable 25-pt wing; DELTA wings now pick the nearest live-chain strike |
| D | Ending NLV correct but `total_pnl` blank | platform sends equity (`starting_capital`/`ending_nlv`), not a P&L column | derive `total_pnl = ending_nlv − starting_capital`; map fees/CAGR/drawdown |
| E | `trade_count` inflated or zero | every daily row counted (unfilled included); `preview_results` dropped `num_filled` | count sessions with fills or non-zero P&L; preserve fill fields end-to-end |
| F | Runs failed with blank cells | preview declared complete on partial coverage | gate completion on `covered_days == total_sessions`, report partial progress |

### Why C mattered most

Probed directly on the platform:

- `LONG_PUT_VALUE = 0.4`, method `WIDTH` → `find_strike_at("put", short_put - 0.4)`:
  1046/1046 sessions, **0 fills**, ending NLV $100,000.
- Same strategy with **25-point** width: **175 fills**, ending NLV $98,403.52, win rate 18.3%.
- `DELTA 0.60`: 1,046 sessions, **0 fills** (wing inside the short strike ⇒ no credit).

After the fix, live sweeps return e.g. `pnl −$695.92, trades 68, win 5.88%` and
`pnl −$298.32` — real numbers that vary by parameter, which is exactly what a sweep needs.

## Code changes

- `packages/zerodtespx_api/dtespx_client/client.py` — health tolerates empty bodies;
  `preview_results` keeps `num_filled`/`num_orders`; reports `covered_days`/`total_sessions`.
- `backend/engine_parts.py` — sub-5-point wing widths backfill to 25 points; DELTA wings
  select from the live chain.
- `backend/optimizers/manager.py` — `total_pnl` derived from equity; percent mapping;
  filled-session trade counting; completion gated on full session coverage.
- `packages/zerodtespx_api/dtespx_client/models.py` — `PreviewResults.covered_days`,
  `total_sessions`.

## Tests

`pytest tests/test_starlark_gen.py tests/test_metrics.py` green; full suite
(**113 passed**) including new regressions for the empty-body health parse, wing
backfill, NLV→P&L mapping, and trade counting. `node --check` clean on edited JS.
