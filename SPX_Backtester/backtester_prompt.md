Build a complete, runnable **0DTE SPX Sweep & WhisperTrades Filter Backtester** web application using a lightweight **Python backend (FastAPI + SQLite + httpx + Optuna)** and a responsive **HTML/CSS/JS frontend** served directly by FastAPI on `localhost` (avoiding browser CORS and local-storage limits while keeping the app portable and zero-build on the frontend). Include a `README.md`, `requirements.txt`, `.env.example`, sample strategy JSON files, and unit tests.

---

### 1. Core Purpose & Architecture
- **Goal:** Run fast, credit-free parameter sweeps against `0dtespx.com` preview mode (`POST /strategies/preview`) with configurable parallel concurrency, while enforcing **WhisperTrades bot automation constraints** on WhisperTrades-eligible parameters and clearly separating/labeling **Non-WhisperTrades parameters** (such as multi-candle ORB confirmation, custom candle aggregation buckets, or future external signal logic).
- **Extensibility:** Design a modular **Signal Provider Registry** (`backend/signals/`) so external signal logic (e.g., candlestick-based Opening Range Breakout/Breakdown windows or custom indicators) can be plugged in later without rewriting the sweep engine, database layer, or metrics calculator.

---

### 2. Authentication & `0dtespx.com` API Integration
- **Base URL:** `https://api.0dtespx.com` (configurable via `.env`, with a Mock/Dry-Run mode toggle for offline testing).
- **Email & Password Login (Default Behavior):**
  - Provide a Login / Account modal and top-bar status indicator where the user enters their `0dtespx.com` **email and password**.
  - Backend authenticates via `POST https://api.0dtespx.com/auth/sessions` with `{"email": "...", "password": "..."}` and receives `{"token": "..."}`.
  - Send the token as the **bare value** in the `Authorization` header (`Authorization: <token>`, **no `Bearer ` prefix**), with `Content-Type: application/json`.
  - **Save Credentials for Auto-Login:** Include a `"Save credentials for auto-login"` checkbox. When enabled, store credentials locally encrypted at rest (using `cryptography.fernet.Fernet` with a locally generated key file in `data/.secret.key` with `0600` permissions, never committed to git). On app startup—or automatically if a `401 Unauthorized` occurs mid-sweep—re-authenticate transparently and resume queued work.
  - Also support optional manual token entry, logout (`DELETE /auth/sessions`), liveness check (`GET /health`), and profile/rate-limit monitoring (`GET /user` to display logged-in email and `usage_percent` in the UI).
- **Pre-Flight Validation:** Before launching a multi-run sweep, validate the first generated Starlark script via `POST /strategies/validate` so syntax or API errors fail fast before consuming worker time.
- **Resilience & Rate Limiting:** Use `httpx.AsyncClient` with `asyncio.Semaphore(concurrency)`, exponential backoff with jitter on `429` / `5xx` responses, and automatic concurrency throttling if rate-limit errors spike.

---

### 3. WhisperTrades vs. Non-WhisperTrades Parameter Classification
Every parameter in the Strategy Builder, JSON schema, and Sweep Editor must be explicitly tagged and visually badged as either:
- **`WHISPERTRADES` (Bot-Confined):**
  - Active weekdays (`DAYS_OF_WEEK`, e.g., `MTWRF`).
  - Entry window constrained to `09:31`–`15:59` ET (WhisperTrades does not enter new positions during `09:30`–`09:31` ET).
  - VIX range (`VIX_MIN`, `VIX_MAX`, `VIX_LEVEL_GATE`).
  - Strike/delta selection (`SHORT_PUT_DELTA`, `LONG_PUT_METHOD` in `["DELTA", "PREMIUM", "WIDTH"]`, `LONG_PUT_VALUE`).
  - Risk/exit settings (`PROFIT_TARGET_PCT`, `STOP_LOSS_PCT`, `USE_TRAILING_STOP`, `ARM_PCT`, `TRAIL_PCT`, `CLOSE_SHORT_ONLY`, `SHORT_DELTA_STOP`).
- **`NON_WHISPERTRADES` (0DTE / Starlark / Custom Signal):**
  - Multi-bar candle aggregation (`LOWER_CANDLE_CLOSE`, `UPPER_CANDLE_CLOSE`), consecutive candle close confirmation (`LOWER_CONFIRMATION_CANDLES`, `UPPER_CONFIRMATION_CANDLES`), opening-range padding % (`LOWER_PADDING_PCT`, `UPPER_PADDING_PCT`), independent lower/upper ORB windows (`LOWER_RANGE_END`, `UPPER_RANGE_END`, `LOWER_FIRST_BAR`, `UPPER_FIRST_BAR`), trigger caps (`MAX_VALID_TRIGGERS`, `MAX_LOWER_TRIGGERS`, `MAX_UPPER_TRIGGERS`), `VIX_MOVE_GATE`, and future external candlestick signal parameters.
- **WhisperTrades Readiness Summary:** When inspecting any backtest run, display a **"WhisperTrades Bot Setup Summary"** panel listing the exact settings to replicate in WhisperTrades and highlighting any active `NON_WHISPERTRADES` parameters that won't map 1:1.

---

### 4. Sweep Modes, Deduplication & Overwrite Control
Support **three sweep execution modes** selectable per batch in the UI:
1. **Grid Search:** Evaluates every Cartesian combination of enabled sweep parameters.
2. **Optuna (TPE Bayesian Optimization):**
   - User specifies **% of total possible combinations** to evaluate (e.g., `10%`, with configurable min/max trial caps) and selects the **target objective metric** (e.g., `sharpe_ratio`, `mar`, `net_profit_usd`, `profit_factor`, `sortino_ratio`, `recovery_factor`) and direction (`maximize` / `minimize`).
   - Uses Optuna's `TPESampler` over the discrete sweep search space, supporting parallel workers via Optuna's `ask()`/`tell()` interface.
3. **Genetic Algorithm (GA):**
   - Configurable **% budget of total combinations** (or population size × generations), crossover rate, mutation rate, elitism count, tournament selection size, and target fitness metric.
   - Evaluates each generation concurrently via the worker pool.

**Deduplication & Overwrite Behavior:**
- Compute a deterministic `param_hash` (SHA-256 of canonical sorted JSON containing `strategy_id`, `signal_type`, and all effective parameter key-values).
- **Default (`overwrite_existing = False`):** Before calling `0dtespx.com`, check SQLite for an existing completed run with the same `param_hash`. If found, **skip the API call** (and for Optuna/GA, immediately feed the cached objective score back to the optimizer so it doesn't waste requests).
- **Overwrite Checkbox (`overwrite_existing = True`):** Re-run matching `param_hash` combinations and replace/update the stored run record in SQLite.

---

### 5. SQLite Database Schema & Exact Computed Metrics
Persist everything in `data/backtester.db` (SQLite in WAL mode for safe concurrent reads/writes):
- **`strategies`**: `id`, `name`, `description`, `signal_type`, `base_params_json`, `sweep_config_json`, `created_at`, `updated_at`.
- **`sweep_batches`**: `id`, `name`, `sweep_mode` (`single`, `grid`, `optuna`, `genetic`), `objective_metric`, `objective_direction`, `budget_pct`, `overwrite_existing`, `concurrency`, `status` (`queued`, `running`, `paused`, `completed`, `cancelled`, `failed`), `total_planned`, `completed_count`, `skipped_count`, `failed_count`, `config_json`, `started_at`, `finished_at`.
- **`backtest_runs`**: Include `param_hash` (indexed), `batch_id`, `params_json`, `starlark_code`, `raw_preview_response_json`, `status`, `error_message`, `created_at`, **plus all required computed columns**:
  - `run_id`, `strategy_id`, `vix_min`, `vix_max`, `short_put_delta`, `profit_target_pct`, `stop_loss_pct`
  - `net_profit_usd`, `gross_profit_usd`, `gross_loss_usd`, `profit_factor`, `mar`, `cagr_pct`, `sharpe_ratio`, `sortino_ratio`, `recovery_factor`
  - `win_rate_pct`, `total_trades`, `winning_trades`, `losing_trades`, `avg_trade_profit_usd`, `avg_winning_trade_usd`, `avg_losing_trade_usd`
  - `max_drawdown_pct`, `max_drawdown_usd`, `best_day_usd`, `worst_day_usd`, `avg_daily_profit_usd`
  - `max_trades_per_day`, `average_trades_per_day`, `win_streak`, `loss_streak`, `avg_trade_duration_minutes`, `total_trading_days`
  - `initial_equity_usd`, `final_equity_usd`, `peak_equity_usd`, `min_equity_usd`
  - `day_of_week_seasonality` (JSON), `week_of_month_seasonality` (JSON), `month_of_year_seasonality` (JSON), `daily_pnls_array` (JSON)

Implement `backend/metrics.py` using `Decimal` for monetary parsing, safely handling edge cases (zero trades, zero gross loss, zero drawdown, single-day runs) without `NaN`/`Infinity` JSON serialization errors.

---

### 6. Frontend Features & Interactive Workflows
Build a clean, dark/light-friendly SPA using **Plotly.js** (via CDN) for fast interactive plotting:
1. **Top Bar:** Auth status (email, `usage_percent`, Login/Logout button), API health indicator, and Mock Mode badge.
2. **Strategy Builder & Sweep Editor:**
   - Create/edit/clone/delete strategies with clear `WHISPERTRADES` vs. `NON_WHISPERTRADES` sections and badges.
   - Configure per-parameter sweep ranges (`start`, `stop`, `step`, or explicit list) with a live **Total Combinations** counter.
   - **Starlark Preview Modal:** Inspect the exact generated Starlark code for any parameter set.
   - **Import / Export Strategies:** Import a `.json` file containing **one or multiple strategies** (with sweep ranges & increments); export selected or all strategies to `.json`.
3. **Sweep Queue & Execution Control:**
   - Queue **one**, **some (checkboxes)**, or **all** strategies in either **Sweep Mode** (`Grid`, `Optuna`, `Genetic`) or **Single Definition Mode**.
   - Controls for **Concurrency** (`1–16`), **Overwrite existing data** checkbox, **Optuna/GA budget % & objective metric**, and **Pause / Resume / Cancel** buttons with live progress bar (completed, skipped-from-cache, failed, req/sec, ETA).
4. **Results Explorer, Scatter Correlator & Multi-Run P&L Comparison:**
   - **Scatter Plot Correlator:** Select **any 2 numeric (`int` or `float`) parameters** from the computed parameters list for X and Y axes (with optional color-by metric and strategy filter).
   - **Click-to-Inspect:** Clicking any point on the scatter plot loads that `run_id`'s **P&L / Equity Curve**, **Seasonality Bar Charts** (day-of-week, week-of-month, month-of-year), **WhisperTrades Setup Summary**, and **Generated Starlark Code**.
   - **Multi-Run P&L Overlay:** Select multiple runs (via Shift-click on scatter plot, checkboxes in the results table, or "Add to Compare" button) to overlay and compare their cumulative P&L curves on a single chart.
   - **Backtest Data Import / Export:** Export filtered or all `backtest_runs` to **JSON or CSV**, and import previously exported backtest data back into SQLite.

---

### 7. Project Directory Organization
Follow this exact, modular layout:
```text
0dte-whispertrades-backtester/
├── README.md
├── requirements.txt
├── .env.example
├── .gitignore
├── data/                         # Runtime SQLite DB & encrypted creds (gitignored)
├── samples/
│   ├── orb_vix_pcs_single.json
│   └── multi_strategy_sweep.json
├── backend/
│   ├── main.py                   # FastAPI entrypoint, static file mount, lifespan
│   ├── config.py                 # Env & settings management (Pydantic Settings)
│   ├── auth.py                   # 0dtespx login, Fernet credential vault, auto-relogin
│   ├── api_client.py             # Async httpx client, /validate, /preview, /user, backoff
│   ├── database.py               # SQLite WAL connection, schema migrations, CRUD
│   ├── models.py                 # Pydantic v2 request/response & parameter schemas
│   ├── param_catalog.py          # Authoritative WHISPERTRADES vs NON_WHISPERTRADES metadata
│   ├── starlark_gen.py           # Deterministic Starlark code generator + size check
│   ├── metrics.py                # Decimal-safe computation of all 40+ metrics & seasonality
│   ├── signals/
│   │   ├── base.py               # Abstract SignalProvider interface
│   │   ├── orb_signal.py         # Opening-range breakout/breakdown Starlark emitter
│   │   └── registry.py           # Signal registry for plugging in external signals
│   └── optimizers/
│       ├── base.py               # Common SweepRunner interface & deduplication logic
│       ├── grid.py               # Cartesian grid generator
│       ├── optuna_runner.py      # Optuna TPE ask/tell async runner
│       ├── genetic_runner.py     # Genetic Algorithm async runner
│       └── manager.py            # Batch queue manager (pause/resume/cancel/concurrency)
├── frontend/
│   ├── index.html
│   ├── styles.css
│   └── js/
│       ├── api.js                # Backend REST wrapper
│       ├── auth_ui.js            # Login modal & account status
│       ├── strategy_ui.js        # Strategy builder, badges, JSON import/export
│       ├── queue_ui.js           # Sweep launcher, Optuna/GA controls, live progress
│       └── results_ui.js         # Plotly scatter, click-to-PnL, multi-run compare, seasonality
└── tests/
    ├── test_starlark_gen.py
    ├── test_metrics.py
    ├── test_optimizers.py
    └── test_deduplication.py

8. Key Coding Rules (Strictly Enforce)
Python Coding Rules
Precision First: Parse all monetary/price JSON string fields from 0dtespx.com using decimal.Decimal—never raw float()—before computing PnL, drawdown, or ratios.

Strict Typing & Validation: Use Python type annotations everywhere and Pydantic v2 models for all API payloads, strategy definitions, and sweep configs.

Safe Concurrency & SQLite: Run SQLite in WAL mode with parameterized queries only (zero string-interpolated SQL). Use asyncio.Semaphore and non-blocking async I/O (httpx.AsyncClient) for parallel preview requests.

Security & Hygiene: Never log passwords, tokens, or decrypted credentials. Exclude data/ and .env in .gitignore.

No Silent NaNs: Sanitize all computed floats before JSON serialization (None instead of NaN/Inf).

Separation of Concerns: Keep FastAPI route handlers thin; all business logic lives in optimizers/, metrics.py, starlark_gen.py, and api_client.py.

Starlark Coding Rules (for starlark_gen.py & signals/)
Valid Starlark Subset Only: No import statements, no class definitions, no try/except, no while loops, and no Python stdlib calls.

Size & Determinism: Generated scripts must be concise (<= 24 KB), deterministic, and cleanly formatted with top-level uppercase parameter constants.

Required Platform Window: Always declare PLATFORM_ENTRY_WINDOW = {"start": "09:31", "end": "15:59"} (or the configured sub-window within those bounds).

Safe Context Usage:

Always check None before using ctx.spx(), ctx.vix(), ctx.option(...), ctx.option_chain(), or ctx.find_strike_by_delta(...).

Use ctx.cmp(a, b) for floating-point comparisons and ctx.snap_to_tick(price) for limit/stop order prices.

Store all per-session mutable state inside ctx.state[...] and reset it completely inside on_session_start(ctx).

Use unique, constant string labels in ctx.open_trade("label", builder_fn) and explicit leg actions ("sell to open", "buy to open", "buy to close").

Guard trailing-stop logic so it is skipped when ARM_PCT >= PROFIT_TARGET_PCT.

Exit methods: select one per strategy via `EXIT_METHOD`.
- `standard` — fixed `PROFIT_TARGET_PCT` + `STOP_LOSS_PCT`.
- `trailing_profit` (WhisperTrades) — arm once profit reaches `ARM_PCT`, then close when profit gives back `TRAIL_PCT` of peak profit.
- `trailing_stop` (custom) — the same trail with no arm requirement.
- `graduated_tp` / `graduated_sl` (custom) — a list of `(minute, %)` steps, minutes counted from the entry fill. A step is in force from the previous step's minute (the fill, for the first) up to and including its own minute: a position filled at 10:01 with `GRADUATED_TP=(30,50),(60,25)` takes profit at 50% or more from 10:01 through 10:31, then at 25% or more through 11:01. After the last step the graduated rule ends (`PROFIT_TARGET_PCT` / `STOP_LOSS_PCT` still apply if set; a long last step such as `(390,25)` keeps a level until the close). `GRADUATED_TP` steps are positive: % of the credit kept on credit structures (100 at most), % gain on the debit paid on debit structures (may exceed 100). `GRADUATED_SL` steps are negative losses in the unit of `STOP_LOSS_PCT` and replace it while in force: % of the credit received on credit structures (any size), % of the debit paid on debit structures (from -100 up to just below 0).
Selecting an exit method must add its related parameters (ARM %/Trail % or the schedule) so they are captured at definition; the generated `_manage` applies them, and time steps count minutes from the recorded entry fill (`ENTRY_MIN_EPOCH` is ignored).

9. ### Portable `0dtespx` API Wrapper (`packages/dtespx_client/`)
Encapsulate **all** `0dtespx.com` HTTP communication, authentication, credential storage, retry logic, and response parsing inside a **standalone, reusable Python package** located at `packages/dtespx_client/` (with its own `pyproject.toml`) so it can be copied or installed (`pip install -e packages/dtespx_client`) into future projects with zero coupling to FastAPI, SQLite, or this app's UI.

use /backtest0dtespx as reference

**Package Structure:**
```text
packages/
└── zerodtespx_api/
    ├── pyproject.toml            # Minimal deps: httpx, pydantic, cryptography
    ├── README.md                 # Standalone usage examples
    └── dtespx_client/
        ├── __init__.py           # Public exports: DteSpxClient, CredentialStore, exceptions, models
        ├── client.py             # Async (and optional sync) client wrapping [https://api.0dtespx.com](https://api.0dtespx.com)
        ├── auth.py               # Email/password login, auto-relogin on 401, Fernet CredentialStore
        ├── models.py             # Typed Pydantic models using decimal.Decimal for monetary fields
        ├── exceptions.py         # Typed errors: AuthError, ValidationError, RateLimitError, ApiError
        └── mock.py               # Drop-in MockDteSpxClient for offline dev & unit tests

Wrapper Design Rules:

Zero App Coupling: dtespx_client must not import anything from backend/, FastAPI, or SQLite. The backend only imports dtespx_client.

Auth & Headers:

login(email, password) calls POST /auth/sessions and stores the returned token.

Sends Authorization: <token> (bare token, no Bearer  prefix) and Content-Type: application/json.

Supports logout() (DELETE /auth/sessions), health() (GET /health), get_user() (GET /user), validate_strategy(source) (POST /strategies/validate), and preview_strategy(source, ...) (POST /strategies/preview).

Pluggable CredentialStore interface (with a default local Fernet-encrypted file store) so future projects can swap in OS keyring, env vars, or a database.

Resilience & Precision:

Built-in asyncio.Semaphore concurrency limiter, automatic transparent re-login on 401 when saved credentials exist, and exponential backoff with jitter on 429 / 5xx (while respecting POST /strategies/preview's server-side queueing when the active-runs cap is reached).

Parse all monetary JSON strings (e.g., "500000", "1.45") into decimal.Decimal inside models.py before returning them to callers.


*(In the main project tree from the previous prompt, remove `backend/auth.py` and `backend/api_client.py` and have `backend/main.py` and `backend/optimizers/` import `DteSpxClient` from `packages/dtespx_client`.)*

---

### Starter Schema Example: `samples/orb_vix_pcs_single.json`
Changes acceptable, reference only

```json
{
  "schema_version": "1.0",
  "strategies": [
    {
      "id": "orb_vix_pcs_v1",
      "name": "ORB VIX-Filtered Short Put Credit Spread",
      "description": "Opening-range breakout/breakdown 0DTE SPX put credit spread with VIX gate and trailing stop.",
      "signal_type": "orb_dual_side",
      "platform_entry_window": {
        "start": "09:31",
        "end": "15:59"
      },
      "parameters": {
        "DAYS_OF_WEEK": {
          "value": "MTWRF",
          "type": "str",
          "scope": "WHISPERTRADES",
          "sweep": { "enabled": false }
        },
        "VIX_MIN": {
          "value": 12.0,
          "type": "float",
          "scope": "WHISPERTRADES",
          "sweep": { "enabled": true, "min": 10.0, "max": 16.0, "step": 2.0 }
        },
        "VIX_MAX": {
          "value": 20.0,
          "type": "float",
          "scope": "WHISPERTRADES",
          "sweep": { "enabled": true, "min": 18.0, "max": 26.0, "step": 2.0 }
        },
        "SHORT_PUT_DELTA": {
          "value": 0.25,
          "type": "float",
          "scope": "WHISPERTRADES",
          "sweep": { "enabled": true, "min": 0.15, "max": 0.35, "step": 0.05 }
        },
        "LONG_PUT_METHOD": {
          "value": "DELTA",
          "type": "enum",
          "options": ["DELTA", "PREMIUM", "WIDTH"],
          "scope": "WHISPERTRADES",
          "sweep": { "enabled": false }
        },
        "LONG_PUT_VALUE": {
          "value": 0.15,
          "type": "float",
          "scope": "WHISPERTRADES",
          "sweep": { "enabled": false }
        },
        "PROFIT_TARGET_PCT": {
          "value": 100.0,
          "type": "float",
          "scope": "WHISPERTRADES",
          "sweep": { "enabled": true, "values": [50.0, 75.0, 100.0] }
        },
        "STOP_LOSS_PCT": {
          "value": 200.0,
          "type": "float",
          "scope": "WHISPERTRADES",
          "sweep": { "enabled": true, "min": 100.0, "max": 250.0, "step": 50.0 }
        },
        "USE_TRAILING_STOP": {
          "value": true,
          "type": "bool",
          "scope": "WHISPERTRADES",
          "sweep": { "enabled": false }
        },
        "ARM_PCT": {
          "value": 50.0,
          "type": "float",
          "scope": "WHISPERTRADES",
          "sweep": { "enabled": false }
        },
        "TRAIL_PCT": {
          "value": 40.0,
          "type": "float",
          "scope": "WHISPERTRADES",
          "sweep": { "enabled": false }
        },
        "SHORT_DELTA_STOP": {
          "value": 0.55,
          "type": "float",
          "scope": "WHISPERTRADES",
          "sweep": { "enabled": false }
        },
        "CLOSE_SHORT_ONLY": {
          "value": true,
          "type": "bool",
          "scope": "WHISPERTRADES",
          "sweep": { "enabled": false }
        },
        "ENABLE_LOWER": {
          "value": true,
          "type": "bool",
          "scope": "NON_WHISPERTRADES",
          "sweep": { "enabled": false }
        },
        "ENABLE_UPPER": {
          "value": true,
          "type": "bool",
          "scope": "NON_WHISPERTRADES",
          "sweep": { "enabled": false }
        },
        "MAX_VALID_TRIGGERS": {
          "value": 2,
          "type": "int",
          "scope": "NON_WHISPERTRADES",
          "sweep": { "enabled": false }
        },
        "MAX_LOWER_TRIGGERS": {
          "value": 1,
          "type": "int",
          "scope": "NON_WHISPERTRADES",
          "sweep": { "enabled": false }
        },
        "MAX_UPPER_TRIGGERS": {
          "value": 1,
          "type": "int",
          "scope": "NON_WHISPERTRADES",
          "sweep": { "enabled": false }
        },
        "LOWER_RANGE_END": {
          "value": "10:00",
          "type": "time",
          "scope": "NON_WHISPERTRADES",
          "sweep": { "enabled": false }
        },
        "LOWER_FIRST_BAR": {
          "value": "10:05",
          "type": "time",
          "scope": "NON_WHISPERTRADES",
          "sweep": { "enabled": false }
        },
        "LOWER_CANDLE_CLOSE": {
          "value": 5,
          "type": "int",
          "scope": "NON_WHISPERTRADES",
          "sweep": { "enabled": false }
        },
        "LOWER_PADDING_PCT": {
          "value": 0.01,
          "type": "float",
          "scope": "NON_WHISPERTRADES",
          "sweep": { "enabled": false }
        },
        "LOWER_CONFIRMATION_CANDLES": {
          "value": 2,
          "type": "int",
          "scope": "NON_WHISPERTRADES",
          "sweep": { "enabled": false }
        },
        "UPPER_RANGE_END": {
          "value": "11:00",
          "type": "time",
          "scope": "NON_WHISPERTRADES",
          "sweep": { "enabled": false }
        },
        "UPPER_FIRST_BAR": {
          "value": "11:05",
          "type": "time",
          "scope": "NON_WHISPERTRADES",
          "sweep": { "enabled": false }
        },
        "UPPER_CANDLE_CLOSE": {
          "value": 5,
          "type": "int",
          "scope": "NON_WHISPERTRADES",
          "sweep": { "enabled": false }
        },
        "UPPER_PADDING_PCT": {
          "value": 0.0,
          "type": "float",
          "scope": "NON_WHISPERTRADES",
          "sweep": { "enabled": false }
        },
        "UPPER_CONFIRMATION_CANDLES": {
          "value": 1,
          "type": "int",
          "scope": "NON_WHISPERTRADES",
          "sweep": { "enabled": false }
        },
        "VIX_LEVEL_GATE": {
          "value": null,
          "type": "float_nullable",
          "scope": "WHISPERTRADES",
          "sweep": { "enabled": false }
        },
        "VIX_MOVE_GATE": {
          "value": null,
          "type": "float_nullable",
          "scope": "NON_WHISPERTRADES",
          "sweep": { "enabled": false }
        }
      }
    }
  ]
}
This format handles both single-strategy and multi-strategy files cleanly (just add more objects to "strategies"), explicitly tags every parameter's scope, and supports both range-based sweeps (min/max/step) and discrete list sweeps (values).


write and store existing strategies [ensure no duplicates]:
whispertrades_ira_bots.md
whispertrades_bot_settings.md

construct and store additional strategies [ensure no duplicates]:
whispertrades-strategies-and-improvements.md [SPX 0DTE only]
10_MECHANICAL_STRATEGIES_FOR_BACKTESTING.md
whispertrades-50-strategies.md [0dte variants only]
STRATEGIES.md [0dte SPX only]


use all files in the root directory as reference and remove them as they become redundant.

use propject .venv python