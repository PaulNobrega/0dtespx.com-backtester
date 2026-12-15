# Troubleshooting journal

Live mode throughout: `USE_MOCK=false`, uvicorn on `127.0.0.1:8000`, authenticated session.
`/api/health` reports `api_reachable: true`, `mode: "live"`. No mock result was ever treated
as a real result; early mock-era numbers were discarded with the database.

## A — every run showed the same P&L

- Symptom: all runs reported the identical Total P&L.
- Root cause: mock-mode preview simulation returned hardcoded metrics.
- Fix: switched to live mode, added `data_source` to runs/batches, surfaced a frontend
  banner so a mock run can never be mistaken for a live one, and cleared the database.

## B — `/health` reported unreachable

- Symptom: the platform answered HTTP 200 but `api_reachable` stayed false.
- Root cause: `/health` answers **200 with an empty body**; `client.health()` called
  `response.json()` unconditionally and raised `JSONDecodeError`.
- Fix: `dtespx_client/client.py` treats 200 as healthy, parses JSON only when present, and
  still raises `ApiError` on real error statuses. Covered by `tests/test_client_health.py`.

## C — strategies submitted fine but produced zero trades

- Symptom: 1,046-session backtests with `num_filled = 0`.
- Live A/B evidence: `LONG_PUT_WIDTH = WIDTH 0.4` → 0 fills; the same strategy at `WIDTH 25`
  → 175 fills, ending NLV 98,403.52; a DELTA-based wing inside the short strike → 0 fills.
- Root cause: sub-point widths collect only tick-rounded credit, so `credit <= 0` rejected
  every entry.
- Fix: `backend/engine_parts.py` backfills any requested width below 5 points to a tradable
  25-point wing; DELTA wings now scan the live option chain instead of arithmetic.

## D — money right but `total_pnl` stored as 0

- Root cause: the platform reports `starting_capital`/`ending_nlv`, not a P&L column.
- Fix: `_map_platform_metrics` derives `total_pnl = ending_nlv − starting_capital`.

## E — `trade_count` inflated then blank

- Root cause: every daily row counted as a trade, and `preview_results` dropped
  `num_filled`.
- Fix: a session counts as traded when it has fills **or** a non-zero P&L; the client keeps
  `num_filled`/`num_orders`; the metrics-only branch falls back to counting non-flat sessions.

## F — percent values applied at the wrong scale

- Symptoms: `move_from_close = 50` behaved as 50%, `orb_padding = 0.01` as 1%, stops and
  targets were orders of magnitude off.
- Root cause: `_pct` returned values `< 1` unchanged, and `normalise_params` multiplied
  sub-unit `move_keys` by 100.
- Fix: `_pct(v) = v / 100` unconditionally and `normalise_params` no longer rescales
  `move_keys`. Verified live: ORB padding at a sane scale produced 2,076 fills where the
  broken scale produced none.

## G — ORB entry windows were inverted and malformed

- Symptoms: `parse: strategy.star:182:3: got if, want indent`, then a missing
  `ctx.between(...)` guard and a dropped `else:` branch.
- Root cause: the ORB tracking block was emitted un-indented, so the source could not parse;
  a catalog default injected a bogus `ORB_RANGE_END = "09:45"` that truncated the ORB range
  and starved the breakout test.
- Fix (`backend/starlark_gen.py`): ORB tracking is emitted with correct indentation and the
  `if/else` guard intact; `_orb_window_end` clamps the range to its window and falls back to
  the entry window when the configured end is invalid.
- Confirmation: the same definitions re-validated live (`valid: true`) and produced real
  fills.

## H — `lib_4dte_pcs` cannot be expressed

- Root cause: the backtester and the platform are 0DTE-only; the entry has no DTE parameter.
- Resolution: documented exception. It is imported but intentionally has no sweep.

## I — a preview that never advanced

- Symptom: a probe stayed at `covered_days: 0` across repeated polls while direct re-runs
  completed.
- Treated as platform-side queue latency. Sweeps poll with a generous deadline and record
  each batch's status; failures carry the API error text rather than a blank cell.
