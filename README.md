# 0DTE SPX Backtester

A local web app for designing, sweeping and comparing 0DTE SPX option
strategies on the [0dtespx.com](https://www.0dtespx.com) platform. You describe a
strategy as a set of catalog parameters; the backend turns it into platform
Starlark and the platform validates and backtests it. Sweeps search the
parameter space with a grid, Optuna TPE, a genetic algorithm or NSGA-II. Every
result is stored in SQLite, and a browser UI covers the whole loop.

**Interface** (the Results card and its parameter correlator):

![The Results card: run filters, the backtest window, and the parameter correlator scatter plot with the Pareto front highlighted.](docs/Screen.png)

## You need your own 0dtespx.com account

Every real backtest runs on the 0dtespx.com platform — this app only drives it.
Register at <https://www.0dtespx.com>, then log in on the app's **Log in** card
with that email and password. The credentials stay on this machine, encrypted
under the gitignored `data/` folder, and are sent nowhere except
`api.0dtespx.com`. There is no shared or demo account, and the app cannot create
one.

For a look around with no account, set `USE_MOCK=true` (below). Mock mode makes
no platform requests and every result is synthetic; the page shows a banner
saying so.

## Requirements

- Python 3.11 or newer (developed on 3.13). Windows, macOS or Linux.
- A current browser. The page loads Plotly and fonts from CDNs, so charts need
  internet access.
- `requirements.txt`: fastapi, uvicorn, pydantic, pydantic-settings, httpx,
  truststore, optuna, numpy, cryptography; pytest, pytest-asyncio, pytest-xdist,
  starlark-pyo3 and playwright for the tests.

## Install

Run every command from the repository root. `.env` and the default `data/` paths
resolve from the current directory.

Windows (PowerShell or cmd):

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python -m playwright install chromium     # optional, browser UI tests only
copy .env.example .env
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

If PowerShell refuses the activation script, use cmd.

macOS, Linux or Git Bash on Windows:

```bash
python3 -m venv .venv                     # Git Bash: python -m venv .venv
source .venv/bin/activate                 # Git Bash: source .venv/Scripts/activate
pip install -r requirements.txt
python -m playwright install chromium     # optional, browser UI tests only
cp .env.example .env
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

Leave `USE_MOCK=false` for live mode. Settings you could change are
`USE_MOCK` and `DATABASE_PATH`; `.env.example` documents the rest.

## Use

Start the server with the command above, then open <http://127.0.0.1:8000>. The
interactive API docs are at <http://127.0.0.1:8000/docs>.

The page works through one card per step:

1. **Log in** (live mode). Enter your 0dtespx.com email and password. The server
   stores them encrypted and logs in again by itself at the next start.
2. **Strategy Library.** Import a JSON strategy set with **Import JSON**, or
   create one with **New Strategy** and fill in the parameters. The builder
   validates as you type.
3. **Sweep Builder.** Select strategies, pick a mode (grid / optuna / genetic /
   pareto) and a budget, then start the sweep.
4. **Queue.** Watch backtests run. The platform is a shared queue, so sweeps
   start them at `DEFAULT_CONCURRENCY` (default 1) and wait when the account is
   at capacity.
5. **Results.** Compare runs in the table, open one for its detail and metrics,
   and use the scatter plot for parameter/metric relationships.

Two more commands:

```bash
python -m backend.main                          # same server, with auto-reload
python scripts/refresh_market_data.py           # refresh the bundled SPX / VIX data
```

Notes:

- Strategies are 0DTE SPX only: same-day SPX legs, defined risk.
- The bundled market data (SPX / VIX closes, SPX EMA seeds) is embedded into
  generated code for the daily SMA, daily RSI, IV rank and EMA crossover
  filters. It is for private backtesting only; see `docs/market_data.md`.
- Gitignored at runtime: `data/` (SQLite database, `.secret.key`, `.secret.enc`,
  refreshed market data).

## Tests

```bash
python -m pytest tests/ --ignore=tests/e2e          # unit suite, mock mode
python -m pytest tests/e2e -q -p no:cacheprovider  # browser UI suites
python scripts/build_sample_strategies.py --check   # strategy-source checks
```

The unit suite takes about 30 minutes and never touches the real platform or
the live `data/`. The browser suites need Playwright's Chromium (skipped
automatically if it is not installed).

## Security

- Credentials are Fernet-encrypted; the key lives in `data/.secret.key`, which
  is gitignored.
- The server binds to `127.0.0.1` by default.
- `docs/Screen.png` shows the Results card: run filters, the backtest window,
  and the parameter correlator with the Pareto front highlighted.
