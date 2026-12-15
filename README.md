# 0DTE SPX Sweep & WhisperTrades Filter Backtester

A local web app for designing, sweeping, and comparing 0DTE SPX credit-spread
strategies against the 0dtespx.com trading simulator API.

Every strategy is **0DTE SPX only**: same-day SPX legs, defined risk, and
Starlark that validates on the platform (`on_tick`, constant trade labels,
`[legs, price, effect]` builders).

## Features

- **Editor laid out by category** — *Entry* and *Exit / Risk* sections (plus
  *Position*), each listing its assigned parameters with a `WT` / `Custom`
  badge and an add menu limited to that category.
- **Exit methods** — pick *Standard*, *Trailing profit* (WhisperTrades ARM% +
  Trail%), *Trailing stop* (un-gated custom trail), or the custom
  *Graduated take profit %* / *Graduated stop loss %* schedules
  (`(30,50),(60,80),(120,90)`). Choosing a method auto-adds its related
  parameters (ARM/TRAIL or the schedule) so they are always captured, and the
  generated strategy applies them (`graduated_tp` closes at the first step
  whose minute and profit are met; `graduated_sl` applies the stop level of the
  most recent step in force).
- **Exactly one compatibility tag per strategy** — tagged **WhisperTrades** only
  when every parameter maps to a real bot setting *and* the entry model is platform-
  expressible; anything using this backtester's own signal engine is **Custom**.
- **Strategy library** — `samples/strategies_library.json` encodes every SPX
  strategy from the WhisperTrades docs (27 entries: PCS/CCS/iron condor,
  straddles, strangles, debit spreads, iron flies, ORB breakout and fade,
  GEX/beta gates). Import it and sweep straight away.
- **Entry models** — fixed-time, opening-range breakout/breakdown, ORB fade,
  MA trend, IV/VIX regime, GEX regime, and SPX beta-weight gate. All selectable
  in the builder; all emit platform-valid Starlark.
- **Two code views** — the preview modal has a *Generated* tab (the validated
  source) and a *Native* tab (readable WhisperTrades-styleStarlark you can copy
  into the 0dtespx UI), with copy + `.star` download.
- **Supporting signals included** — economic-event blackout calendar (FOMC,
  CPI, NFP, OpEx), GEX wall/flip gates, VIX percentile rank, and EMA/SMA
  filters are computed by the backtester and exposed as catalog parameters
  with `WHISPERTRADES` / `NON_WHISPERTRADES` badges.
- **Sweeps that actually persist** — grid ranges, dedup, and per-run metrics
  including CAGR, Sharpe, win rate, drawdown; results feed the correlator.
- **UI verified end-to-end** — `scripts/ui_smoke.py` drives Chromium through
  create → sweep → CAGR-vs-Win-Rate plot → click-to-inspect P&L.

## Quick start

```bash
# 1. Create and activate the virtual environment
python -m venv .venv
.venv\Scripts\activate          # Windows
# source .venv/bin/activate     # macOS/Linux

# 2. Install dependencies
pip install -r requirements.txt

# 3. (Optional) configure environment
copy .env.example .env

# 4. Run the server
.venv\Scripts\python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000 in a browser. Log in with your 0dtespx.com
credentials (or paste a manual API token).

## Running tests

```bash
# Unit tests (generator, metrics, optimizers, dedup)
.venv\Scripts\python -m pytest tests/ -v --ignore=tests/e2e

# Browser-driven UI smoke (needs the server running on :8000)
.venv\Scripts\python scripts/ui_smoke.py http://127.0.0.1:8000

# Real-API sweep round trip (server + login required)
.venv\Scripts\python tests/e2e/test_real_sweep.py http://127.0.0.1:8000
```

## Project layout

```
backend/            FastAPI app (config, db, models, metrics, optimizers, signals)
frontend/           Zero-build HTML/CSS/JS UI (Plotly via CDN)
packages/zerodtespx_api/
  dtespx_client/    Portable async client for api.0dtespx.com (no backend deps)
samples/            Example strategy JSON files (single + multi-strategy sweep)
scripts/            Library generator + browser smoke test
tests/              Unit tests (starlark generation, metrics, optimizers, dedup)
data/               SQLite db + encrypted key file (created at runtime, gitignored)
results/            Exported run data
SPX_Backtester/     Original specification
whispertrades_docs/ Reference documentation used to build the samples
```

## Sample strategies

`samples/orb_vix_pcs_single.json` — a single ORB VIX-filtered short put credit
spread with several enabled parameter sweeps (schema v1.0).

`samples/multi_strategy_sweep.json` — 13 strategies extracted from the
WhisperTrades bot documentation (IRA bots, community bot settings, mechanical
strategies), each 0DTE SPX only, ready to import via the *Import JSON* button.

`samples/strategies_library.json` — **every** SPX strategy described in
`whispertrades_docs/*.md`, each with a platform-valid `signal_type`, a
defined-risk structure, and source attribution. Regenerate after editing the
catalog:

```bash
.venv\Scripts\python scripts/build_sample_strategies.py
```

## API notes

- Auth: `POST /auth/sessions` returns a bare token; send it in the
  `Authorization` header **without** a `Bearer ` prefix.
- Rate limits: 429/5xx responses are retried with exponential backoff + jitter.
- Sweeps stream live progress over WebSocket at `/ws`.

## Security

Credentials are encrypted with Fernet before writing to `data/.secret.key`
(file mode 0600 on POSIX). Delete that file to forget stored credentials.