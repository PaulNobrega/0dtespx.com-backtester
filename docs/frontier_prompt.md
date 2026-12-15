## Mission

Use the UI (browser + vision) to test the software using real data with live API, starting with a completely empty database. Before considering a task complete re-read this file to ensure nothing was missed and the next steps are clear.

You are working in the **0DTE SPX backtester** project (`d:/PROGRAMMING/backtest0dtespx`). A FastAPI backend serves a zero-build HTML/CSS/JS frontend; uvicorn runs at `127.0.0.1:8000`. Strategies live in `strategies_import.json` (95 entries). Each entry has a `strategy_id`, `name`, `signal_type`, and a `parameters` map validated against the catalog in `backend/param_catalog.py` (`ALL_PARAMS`). The backend turns each definition into Starlark source with `backend/starlark_gen.py::generate_strategy_code`.

Your job, in order:

1. **Build every strategy** from `strategies_import.json` into the app ONE at a time via the UI DO NOT USE IMPORT OPTION WE NEED TO TEST FUNCTIONALITY.
2. **Sweep one variable per strategy** — pick the single most important sweepable parameter for each strategy and test 2–3 candidate values using the **grid** optimizer. one at a time via the UI DO NOT USE IMPORT OPTION WE NEED TO TEST FUNCTIONALITY. 
3. **Troubleshoot on the fly.** When the UI, a strategy or sweep fails, diagnose the root cause and fix whichever layer is wrong: the JSON definition, the project code (generator, catalog, optimizers, API), or both. Re-run until every one of the 95 strategies succeeds end to end. you can validate your starlark code via the ui at https://www.0dtespx.com/research/strategies/new/code (same credentials) or inspect for the api endpoints for validation. We need our code to convert to starlark properly for all strategies. Also inspecting the site may help improve our use of the api if we learn anything new
4. **Assess UI, inputs, and outputs at every step.** After each phase, verify the UI renders correctly, inputs are accepted, and outputs (metrics, sweep results, run detail) are complete and sane. Debug anything broken before moving on.
5. **Conduct this serially for the whole set** each strategy is defined, sweep is configured, sweep is run.  At each step asses outputs to ensure things are working.  Ensure UI is behaving as expected.
6. **Final optimisation runs** on strategy `ira_pcs_10_40_mf_am`:
   - a full **optuna** sweep over all its sweepable variables (`sweep_mode: "optuna"`), then
   - a **genetic** optimisation of the same variable space (`sweep_mode: "genetic"`).

## Ground rules

- Work incrementally: build → sweep batch → inspect → fix → repeat. Do not attempt all 95 sweeps blind in one shot; batch them (e.g. 10–15 strategies per batch), check results, then continue.
- **Queue the whole set through the API and let the backend serialise it.** The sweeps are serialised by a backend lock and each live backtest takes several minutes over ~1,047 sessions, so queue all batches up front (`POST /api/sweeps` with `strategy_ids: [<uuid>]`, one parameter each) and poll — do not launch batch after batch by hand, and never run extra long-lived previews alongside the queue.
- **Sweep parameters by UUID.** `POST /api/sweeps` expects the strategy's database `id` (a UUID), not the `strategy_id` slug from `strategies_import.json`. A slug silently resolves to nothing and the batch fails with `Selected strategy <slug> no longer exists`.
- Every fix must keep `pytest tests/test_starlark_gen.py tests/test_metrics.py` green. Run it after each code change.
- Keep the frontend valid: run `node --check frontend/js/strategy_ui.js` (and any other edited JS file) after edits.
- Restart uvicorn after backend changes: `taskkill /F /IM uvicorn.exe` then `.venv\Scripts\uvicorn.exe backend.main:app --host 127.0.0.1 --port 8000`. Confirm with `curl http://127.0.0.1:8000/api/health`.
- Windows cmd shell: no `tail`/`grep`; pipe output to a file and read it, or use `findstr`.
- Prefer fixing the generator/catalog over hand-editing generated Starlark — the JSON + code are the source of truth.
- Log a short troubleshooting journal (what failed, root cause, fix, re-run result) so the final report can summarise it.
- **Respond in English.** All replies, the journal, and the final report are written in English.
- **Never fabricate data.** Any number that reaches the UI must come from the platform's live response (or from project code that derives it from that response). No placeholder curves, no synthesised shapes, no repeated constants. If a value is genuinely unavailable, show it as missing/blank rather than inventing one.
- **Inspect every plot and every output** for each run, not just the headline metric. Confirm the shape is consistent with the underlying data (an equity curve of a losing strategy must not look like a tidy repeating sawtooth). Report what a plot is drawn from before claiming it is correct.

### No silent hangs

Background work must never wedge the queue without explanation. Standing rules:

- **Confirm there is exactly one listener on the port** (`Get-NetTCPConnection -LocalPort 8000 -State Listen`). Two launcher processes with the same command line are normal on Windows (the venv `uvicorn.exe` wrapper plus its child); only the owning socket counts. Do not "fix" a stall by killing PIDs until you have checked the port owner.
- **Never run more than one preview-heavy probe at a time.** Several concurrent diagnostics fill the platform queue and starve the real sweep, which looks exactly like a hang.
- **Verify a steal of the serialisation lock cannot happen.** `run_sweep` takes `_run_lock` and only releases it in the `finally` block. Any path that exits without passing through that block (a task killed outside the try, a future refactor) wedges every later batch. When touching that code, re-read the release paths first.
- **Always hold a reference to a spawned task** (`active_sweeps[batch_id] = task`). Detached tasks can be garbage-collected mid-run.
- **Release the serialisation lock on every exit path**, including `CancelledError`. A cancelled batch that leaks the lock blocks every queued batch forever. Guard releases so a leaked lock is never released twice.
- **Run the watchdog**: `python scripts/sweep_guard.py --stuck-after 1800 --poll 60`. It flags any batch that makes no progress within the window, dumps the evidence (`run count`, `updated_at`, in-flight payload), and cancels the batch so the queue advances and the cause can be inspected. Read `data/sweep_guard.log` afterwards.
- When a stall is found, record three facts before cancelling: how many runs landed, the timestamp the batch last advanced, and whether a preview was even submitted. `last_raw = None` means the work never reached the platform — that is a local scheduling bug, not platform latency.

## Phase 1 — Build all strategies

1. Load `strategies_import.json` and POST it to `/api/strategies/import`. The response reports per-strategy status; collect failures.
2. For each failure, classify it: unknown parameter (catalog gap), bad value shape, generator crash, or platform validation rejection (`/api/strategies/validate-definition`). Fix the JSON entry, the catalog (`backend/param_catalog.py`), or the generator (`backend/starlark_gen.py`, `backend/engine_parts.py`) as appropriate.
3. Success criterion: 95/95 strategies imported with generated Starlark that passes platform validation.

## Phase 2 — One-variable grid sweep per strategy

1. For each strategy choose **one** sweepable parameter (the one its definition most depends on, e.g. `SHORT_PUT_DELTA`, `VIX_LEVEL_MAX`, `PROFIT_TARGET_PCT`, `STOP_LOSS_PCT`, `ENTRY_TIME`). Record the choice and why.
2. Sweep it with 2–3 values via `POST /api/sweeps`:
   ```json
   {
     "name": "<strategy_id> grid sweep",
     "strategy_ids": ["<uuid>"],
     "sweep_mode": "grid",
     "objective_metric": "total_pnl",
     "objective_direction": "maximize",
     "budget_pct": 100,
     "grid_params": {"PARAM": {"values": [v1, v2, v3]}}
   }
   ```
3. Poll `GET /api/sweeps/{batch_id}/progress` until the batch completes; check `GET /api/runs?batch_id=...` for per-run metrics. A run is successful when it has metrics and no error field.
4. Troubleshoot failures the same way as Phase 1 (JSON, code, or both). Common suspects: param hash collisions in dedup (`overwrite_existing: true` if a re-run is needed), missing metric mapping in `backend/optimizers/manager.py::_map_platform_metrics`, sweepable-parameter gaps in `get_sweepable_params()`.
5. Success criterion: every strategy has at least one completed grid-sweep batch with scored runs.

## Phase 3 — Final runs on `ira_pcs_10_40_mf_am`

1. **Optuna**: `sweep_mode: "optuna"` with `grid_params` covering **all** sweepable variables of this strategy (ranges from the catalog's `sweep_min`/`sweep_max`/`sweep_step`, or explicit `values`). Set `optuna_params.n_trials` to a sensible number (e.g. 40–80) so the run finishes in reasonable time.
2. **Genetic**: same variable space, `sweep_mode: "genetic"` with `genetic_params` (e.g. population_size 30, generations 15) — keep total trials under the 5000 cap.
3. Compare results: report best objective value and parameters for each mode; sanity-check that the best runs appear in the Runs table with correct metrics.

## Phase 4 — UI assessment (run after every phase, not just at the end)

Checklist per phase:

- **Import**: all 95 strategies listed in the strategy library; badges/categories render; delete-all works.
- **Builder**: open a builder for a swept strategy — tabs show params, exit-method select has no duplicate trailing-stop row, param rows accept edits, validation errors surface inline.
- **Sweeps**: sweep form accepts grid/optuna/genetic modes; progress bar updates; results table shows runs with metrics; run-detail modal opens and shows the generated Starlark.
- **Outputs**: objective scores are numeric and non-null for completed runs; failed runs show an error message, not a blank cell.
- **Plots must be measured data.** Open the run detail and look at the equity curve. It is drawn from the platform's per-session rows (`backtest_runs.equity_curve_json`), never from a synthesised shape. Trace at least one run end to end: the point count should match the sessions actually traded, and the curve should track the run's own daily P&L. If a curve looks like a regular repeating pattern, the data source is wrong — fix the producer (persist and serve the real series) instead of adjusting the chart.

Fix any UI defect immediately (frontend files: `frontend/js/strategy_ui.js`, `results_ui.js`, `queue_ui.js`, `index.html`), re-check with `node --check`, reload the page, and re-verify.

## Definition of done

- 95/95 strategies imported and validated.
- 95/95 one-variable grid sweeps completed with scored runs (or a documented, justified exception).
- Optuna + genetic runs for `ira_pcs_10_40_mf_am` completed; best results recorded.
- All tests green (`pytest`, `node --check`).
- Troubleshooting journal written: each failure → root cause → fix → confirmation.
- Final summary report: strategies fixed, code changes made (files + why), sweep winners per strategy, and the two optimisation outcomes for `ira_pcs_10_40_mf_am`.
- Every run inspected at the UI: metrics numeric, run detail renders, and the equity curve traced back to the platform's own per-session data.
- No sweep batch left `running` without a recorded explanation, and `data/sweep_guard.log` shows no uninvestigated stalls.
