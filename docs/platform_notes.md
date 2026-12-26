# 0dtespx.com platform notes

Reference notes on the 0dtespx.com backtesting platform as this project uses it:
the HTTP API the client calls, the Starlark runtime the generator writes for,
what is still unknown, and the problems we hit and how the code handles them now.
Live observations are from December 2026.

Each statement is one of four kinds:

- **Documented**: from the platform's own material: `docs/reference/`, or its public pages
  (Primary sources), cited by page as "Documented (/learn/orders)" and the like.
- **Observed**: seen in live runs by this project.
- **Code**: what this project's code does (the file is named).
- **Inferred**: our reading of the documented material or of observations. The platform
  does not state it. Where the code depends on such a point, [section 6](#6-unknown-or-unverified)
  says how it copes.

Open questions are listed in [section 6](#6-unknown-or-unverified).

## Primary sources

| Source | What it is |
|---|---|
| [`docs/reference/platform_starlark_examples.md`](reference/platform_starlark_examples.md) | Two answers from the platform's strategy assistant, saved verbatim. It covers the skeleton, builders, strike helpers, exits, data sources and what does not exist. This is the main source for `ctx` semantics. |
| [`docs/reference/orb_dual_side_known_working.star`](reference/orb_dual_side_known_working.star) | A dual-side opening-range strategy that validates and runs on the platform. |
| [`docs/reference/platform_sample_pcs_1555.star`](reference/platform_sample_pcs_1555.star) | A platform sample: a 15:55 credit spread with a delta exit. |
| https://www.0dtespx.com/learn/strategy-code | The platform's strategy-code page (cited in `backend/starlark_gen.py`): the `ctx` reference, builders and `worst`, leg actions, what a save enforces, and the editor's template. |
| https://www.0dtespx.com/learn/orders, `/learn/bots`, `/learn/backtesting`, `/learn/api/strategies` | The order types and fill rules, the re-pricing of a strategy's orders, how results are computed, and the Strategies API (Validate's checks, the session log). These pages and the strategy-code page were read on 2026-12-24 and are not saved in `docs/reference/`; what these notes cite from them is as of that day. |
| `packages/zerodtespx_api/dtespx_client/` | The HTTP client: `client.py`, `models.py`, `auth.py`, `mock.py`, and `exceptions.py` (`ApiError`, `AuthError`, `RateLimitError`). |
| `tests/starlark_harness.py` | The offline mock-ctx harness. Each undocumented platform behaviour is a knob there, so tests can check the generated code under every option. |

If this file disagrees with the platform's own material (`docs/reference/`, the pages above)
about the platform, that material wins.
If it disagrees with the code about what the code does, the code wins.

## 1. Connection

- Base URL `https://api.0dtespx.com` (`API_BASE_URL`). JSON over HTTPS.
- **TLS.** The client checks certificates against the operating system's trust store
  through `truststore` (`_ssl_verify` in `client.py`). This is needed on networks that
  re-sign HTTPS with an internal root CA (corporate TLS inspection). Without
  `truststore` the client falls back to httpx's bundled certifi CAs. On such a network,
  login and every call then fail with `CERTIFICATE_VERIFY_FAILED`. Certificate checking
  is never turned off. Any new script that talks to the platform should use the OS
  trust store the same way.
- Per-request timeout: `API_TIMEOUT` (30 s).
- `USE_MOCK=true` swaps in `MockDteSpxClient`, which makes no network calls. Mock runs
  carry `data_source: "mock"` and never serve as cache hits for live sweeps.
- The mock validator only checks syntax. It parses the source with `starlark-pyo3` when
  that package is installed. Without it, regular expressions catch only `import`, `class`
  and `try`/`except` lines (`mock.py`). It never checks the `ctx` API or the size limit.

## 2. Endpoints the client calls

| Method and path | Token | Client method | Used for |
|---|---|---|---|
| `POST /auth/sessions` | no | `login_and_store`, `restore_session` | login, session restore at startup, re-login after a 401 |
| `DELETE /auth/sessions` | yes | `logout` | logout (errors are ignored) |
| `GET /user` | yes | `get_user` | `/api/auth/user` |
| `GET /health` | no | `health` | the reachability probe behind `/api/health` |
| `POST /strategies/validate` | yes | `validate_strategy` | `/api/strategies/validate`, `/api/strategies/validate-definition` |
| `POST /strategies/preview` | yes | `preview_strategy` | one backtest per sweep candidate |
| `GET /strategies/preview/{hash}/results` | yes | `preview_results` | polling a backtest |
| `POST /strategies/preview/abandon` | yes | `abandon_preview` | cancel, timeout, stall, shutdown |

### 2.1 Authentication

- Request `{"email": ..., "password": ...}`. Response `{"token": "..."}`.
  A 401 means wrong credentials. A response without `token` is an error.
- Authenticated calls send the token bare: `Authorization: <token>`, with no `Bearer` prefix.
- Token lifetime is not documented. On a 401 the client logs in again with the stored
  credentials and repeats the request. If that fails, the call raises `AuthError`.
  The re-login is single-flight: when many requests get a 401 at once, one of them logs
  in and the others retry with its new token, so a token expiry during a sweep at
  concurrency 10 costs one `POST /auth/sessions`, not one per request. Whether a new
  login ends the account's older sessions is not known; the single login makes it not
  matter. A 401 on a request's last attempt does not log in. After a failed re-login,
  requests refused with the same token fail at once for 5 s. A backtest whose polls end
  in an authentication error more than 3 times in a row fails and is abandoned.
- Credentials are stored encrypted. The Fernet key is `data/.secret.key`
  (`SECRET_KEY_FILE`). The encrypted email and password are in `data/.secret.enc`
  next to it. The server restores the session from them at startup. Logout deletes
  `.secret.enc`. Deleting both files also forgets them.

### 2.2 `GET /user`

The model reads `email`, `usage_percent` and `rate_limit` and keeps extra fields.
`/api/auth/user` passes on `email` and `usage_percent` and drops `rate_limit`.
The UI shows only the email. The meaning of `usage_percent`
and the shape of `rate_limit` are not documented, and the code does not act on either.

### 2.3 `GET /health`

When healthy it answers HTTP 200 with an empty body and no content type. The client
treats any 200 as healthy and parses JSON only when a body is present. `/api/health`
probes it without a login (3 s timeout, no retries, result cached for 15 s). It reports
`api_reachable`, `authenticated` and `mode` (`live` or `mock`). In mock mode there is
no probe, and `api_reachable` is `null`.

### 2.4 `POST /strategies/validate`

- Request `{"source": "<starlark source>"}`.
- Valid: `{"ok": true, "source_hash": "..."}`.
- Invalid (observed): HTTP 400 with a body like
  `{"error": "invalid_source", "message": "The code failed validation: compile: strategy.star:361:26: undefined: trig_lo (did you mean trig_l?)"}`.
  The message gives the first problem with its line and column. Parse errors look like
  `parse: strategy.star:182:3: got if, want indent`. `invalid_body` is the other error
  code the backend recognises.
- The client raises `ApiError` on the 400. `/api/strategies/validate` answers 400 with the
  platform text when that text contains `invalid_source` or `invalid_body`, and 500 for
  any other platform error. `/api/strategies/validate-definition` answers `valid: false`
  with the text in `errors`.
- A 200 body `{"ok": false, "error": ..., "message": ...}` is also read as invalid. A 200
  body without `ok` or `valid` does not parse (`ValidationResult` requires `valid`).
  Validate-definition then reports the parse error text, and `/api/strategies/validate`
  answers 400 or 500.
- In mock mode, `/api/strategies/validate` answers 200 with `valid: false` and the syntax
  error, because the mock returns a result instead of raising.
- Only this endpoint is authoritative. The offline harness uses `starlark-pyo3`, not the
  platform's interpreter.
- Validate also checks the strategy on a trading session, and says so when it placed no order
  there: "This strategy placed no order on the trading session we checked" (Observed, December
  2026, as reported to this project). It is a notice, not a refusal. It showed for
  `ccs_iv_rank_breakout` and `ccs_vix_iv_dual_filter`, whose live runs made almost no trades
  (section 7), and not for `pcs_vix_filtered_0dte` or `delta_targeted_ic`, which trade. Read
  it as: on that session the code never called `ctx.open_trade`, or every builder call
  returned `None` (Inferred). Either way that check did not exercise the entry, so it proves
  nothing about the entry's step cost (section 5.1).

### 2.5 `POST /strategies/preview`

- Request `{"source": "<starlark source>"}`. The request model also has `config` and
  `abandon_hash`. The app sends neither. It sends no date range either, so every backtest
  covers every session the platform has.
- The response comes in two shapes, and both are accepted: `{"source_hash": ..., "status": ...}`
  or `{"queued": true, "snapshot": {...}}`. From the snapshot the client takes
  `source_hash` (or `hash`), and otherwise `backtest_id` (or `id`). If none is present,
  the candidate fails with "Preview API did not return a source hash".
- The `backtest_id` fallback may poll the wrong id. `models.py` notes that `backtest_id`
  is a UUID, not the hash the results endpoint takes. A wrong id gets 404s, which count
  as `processing`, so such a candidate would wait out the 3600 s polling limit before failing.
- A capacity refusal (a 429, or an error with code `too_many_active_backtests`) is
  back-pressure, not a failure. See [section 3](#3-request-limits-and-back-pressure).
- Any other error fails the candidate at once. The error text is stored with the failed run.

### 2.6 `GET /strategies/preview/{hash}/results`

The sweep manager polls this every 10 s. A 404 means the backtest is not registered yet,
so the client reports it as `processing`.

The body is `{"snapshot": {...}}`. An older form put the same fields at the top level,
and both are parsed by `parse_preview_payload` (`client.py`). Fields the code reads:

| Field | How the code uses it |
|---|---|
| `exec_status` | Executor state. The code handles values such as `queued`, `running` and `idle`. |
| `covered_days`, `total_sessions` | Progress. The backtest is complete when `covered_days >= total_sessions`. |
| `error` | Platform error: a string, an object (`code` / `error` / `message` / `detail`, optional `line` / `column`), a list, or `true`. Placeholders such as `null`, `""`, `{}` or `{"code": null}` mean no error. |
| `message` | Error text used when `exec_status` is a failure value. |
| `window_from`, `window_to`, `window_label`, `slippage_setting` | The backtest window (first and last session, the label "all trading sessions") and the slippage setting ("0.05"). Stored per completed run with `total_sessions` as `window_sessions` (`backend.metrics.backtest_window`; `date_from` / `date_to`, then `session_dates`, are fallbacks). Runs stored earlier get them from their raw payload at the next start. |
| `date_from`, `date_to`, `session_dates`, `update_allowed` | Present in the payload. Used only as window fallbacks (see above). |
| `new_sessions_available` | Present in the payload. Not used. |
| `results.metrics` | The platform's summary metrics (see below). |
| `results.days[]` | One row per session: `date`, `net_pnl`, `gross_pnl`, `fees`, `num_filled`, `num_orders`, `nlv`, plus `orders[]` and `trades[]`. |
| `results.equity_curve[]` | Optional points with `date` and `nlv`. |
| `results.trades[]` | Optional per-trade records. |

Status mapping:

| Status | When |
|---|---|
| `failed` | The error field is not blank, or `exec_status`/`status` is a failure value (`error`, `failed`, `crashed`, `aborted`, `cancelled`, `rejected`, `timeout` and similar). |
| `completed` | Day rows exist and `covered_days >= total_sessions`. If the coverage fields are missing, only when `exec_status` is `idle`, `done`, `completed`, `finished` or `succeeded`. |
| `processing` | Everything else. Partial snapshots already carry metrics and day rows. They are never recorded as finished. |

Keys read from `results.metrics` (`_PLATFORM_KEYS` in `backend/metrics.py`):
`ending_nlv`, `total_return`, `cagr`, `sharpe_annualized`, `sortino`, `calmar`, `win_rate`,
`profit_factor`, `max_drawdown`, `max_drawdown_amount`, `fees`, `best_day`, `worst_day`,
`longest_win_streak`, `longest_loss_streak`, `n_trading_days`, `total_pnl`, `net_pnl`,
`gross_pnl` and `starting_capital`, plus a few aliases. `total_return`, `cagr`, `win_rate`
and `max_drawdown` are fractions. Unknown keys are not mapped.

Null and nested values are handled at two levels. The parsed snapshot
(`PreviewResults.metrics`) turns numeric strings into `Decimal` and keeps null, nested
and text values as they are, so parsing never fails on them. `map_platform_metrics` then
skips null and nested values, so they never become run metrics.

How these become run metrics is defined in `backend/metrics.py` (`METRIC_DEFINITIONS`,
served at `/api/metrics`). The points that depend on the platform:

- Platform fractions are converted to percent exactly once.
- When the platform reports `cagr`, `sharpe_annualized`, `sortino`, `calmar`,
  `total_return`, `best_day`, `worst_day` or `fees`, its figure is used. Its `win_rate`,
  `profit_factor` and streaks are used only when the statistics count traded sessions
  (`stats_basis: "session"`).
- Drawdown is computed from the per-session equity series (starting capital plus
  cumulative P&L), as a positive magnitude against the running peak. The platform's
  `max_drawdown` is used only when no complete series exists.
- `total_pnl` is the platform's figure if present. Otherwise it is ending NLV minus
  starting capital, and failing that, the sum of session P&L.
- Starting capital comes from the payload when reported. Otherwise it is ending NLV minus
  the sum of session P&L. Failing that, it is ending NLV / (1 + `total_return`). Failing
  that, $100,000 is assumed (`DEFAULT_STARTING_CAPITAL`). Each fallback adds a warning to
  the run. The live baseline run started at $100,000.
- Day rows count order fills (`num_filled`), not trades, and fills carry no realized P&L.
  The live baseline run had no per-trade P&L records. Its trade statistics therefore count
  traded sessions (`stats_basis: "session"`), and fills are a separate `fills_count`.
- The MAR ratio is always computed by the backend: full-period `cagr_pct / max_drawdown_pct`.
  Because the platform's CAGR is used when reported, MAR can divide the platform's CAGR by
  the backend's equity-series drawdown. MAR is null when either value is unknown or the
  drawdown is 0. The Calmar ratio may be the platform's own figure.
- The raw payload is stored with each run (`raw_response`) for audit.

### 2.7 `POST /strategies/preview/abandon`

Request `{"source_hash": "..."}`. It is sent best effort (5 s timeout, and errors are only
logged) in four cases: a sweep is cancelled, a backtest times out, a backtest stalls, or
the server shuts down cleanly. It is not sent when the platform itself reports a failure.
Whether the platform stops the backtest at once is not verified.

## 3. Request limits and back-pressure

The platform does not publish its limits. The code handles them in these layers:

| Layer | Setting | Behaviour |
|---|---|---|
| HTTP requests | `API_CONCURRENCY` (default 8, range 1-64) | Limits concurrent HTTP requests from one client. The connection pool is twice that size. It does not limit backtests. A request holds its slot only while it is on the wire, never while it waits to retry or logs in again (`client.py`, `_request`). Each backtest in flight polls once every 10 s, so 16 in flight make about 1.6 requests per second. 8 slots only fall behind when the average request takes longer than 5 s. Even then polls are delayed, not failed. The polling deadlines are wall-clock (3600 s, and 900 s without progress), far longer than such a delay. |
| Client retries | `API_MAX_RETRIES` (default 3) | **429:** waits for the `Retry-After` header (seconds or an HTTP date). Failing that, it uses the body's `retry_after_seconds` / `retry_after`. Either value is capped at 120 s. Failing both, it backs off exponentially (2^n s plus jitter, at most 30 s, at least 3 s for `too_many_active_backtests`). **5xx, timeouts and connection errors:** exponential back-off. **401:** logs in again (once for all concurrent 401s, section 2.1) and retries. The waits and the re-login run outside the `API_CONCURRENCY` slot, and every attempt is sent with the newest token. A request-rate 429 (one without the capacity code) sets a client-wide hold-off: no request of the client is sent until its `Retry-After` has passed, so the other requests do not each collect a 429 during the advertised window. A capacity 429 delays only its own retry. A capacity 429 of a backtest submission (`POST /strategies/preview`) is not retried at all: `preview_strategy` raises it on the first refusal (with its `Retry-After`), so the sweep's back-pressure (next row) sees every refusal and each refusal costs one POST. Every retry is logged (`Platform API retry (<kind>): <method> <path> -> <status> <code>; attempt n of m, retrying in <s>s`, path without query string, no credentials) and counted by kind (`rate_limited`, `server_error`, `timeout`, `connection_error`, `relogin`; `relogin` counts successful re-logins only). Capacity refusals are logged at INFO, because the sweep handles them (`not retried here, the caller decides when to submit again` for a submission); everything else at WARNING. A request that still fails after its last retry is logged as `giving up` and counted as `exhausted`, except a capacity refusal, which goes to the sweep's back-pressure. `GET /api/system/status` returns the counts as `api_retries`. |
| Submission back-pressure | none | `_submit_preview` (`backend/optimizers/manager.py`): after a capacity refusal its back-off timer is `Retry-After` or its own back-off (5 s, doubling to at most 60 s), whichever is longer, then a random 0-25 % longer, so several refused submissions spread out. Then it submits again. Nothing is resubmitted while the sweep is paused. At concurrency 1 the candidate fails after 3600 s of refusals from its first attempt. Above 1, the sweep adapts to the account's limit (`_PlatformSlots`): after a refusal it holds new submissions to the number of backtests the platform has accepted and still runs. The refused submission gives its slot back and waits in a retry queue that is served before any new candidate, oldest refusal first. Its head resubmits as soon as one of the sweep's backtests finishes, or when its timer expires if capacity is held elsewhere. After as many acceptances in a row as the current cap, the cap rises by one again, up to `concurrency`. That raise probes for capacity: when the probe is refused, the run of acceptances the next probe needs doubles (at most 8 times the cap), and a probe the platform accepts resets it. At a fixed account limit L the probes therefore cost one refusal after L, 2L, 4L, 8L, 8L ... acceptances. A candidate then fails only after 3600 s in which no backtest of the sweep was accepted or finished. Each refusal is logged at WARNING with the submission's and the process's running counts and the number of backtests in flight; changes of the cap are logged at INFO. `GET /api/system/status` returns `capacity_refusals`, `backtests_in_flight` and `submissions_waiting`. |
| Polling | none | Polls every 10 s. A 429 that reaches the manager waits for `Retry-After` (at least 10 s). 404, 5xx and network errors keep polling. A payload that cannot be parsed fails at once. Any other 4xx fails the candidate. |
| Backtests in flight | sweep `concurrency` (`DEFAULT_CONCURRENCY=1`, range 1-16) | The most backtests one sweep has in flight, over all its strategies (submit, polling and abandon). At 1 the strategies run one after another. Above 1, up to that many strategies are searched at once and share the cap (`_PlatformSlots` in `manager.py`). The same candidate is never submitted twice in a sweep, even while its first backtest is running. Sweeps run one at a time, behind one lock per server process. |

Deadlines per backtest (`preview_timeout`, 3600 s):

- Submission retries capacity refusals for up to 3600 s from the first attempt (at
  concurrency 1), or for as long as the sweep's other backtests keep being accepted or
  finishing, until 3600 s pass without either (above 1).
- Polling then has its own 3600 s limit, counted from the accepted submission. In the
  worst case one candidate takes about 7,200 s.
- Once coverage has started, 900 s without progress fails the backtest as "stalled" and
  abandons it.
- A backtest still at 0 covered sessions is treated as queued. Only the polling limit
  bounds it.

Not known: how many backtests an account may run at once, and the request-rate limit. The
code `too_many_active_backtests` comes from an earlier client of this project. Raise
`concurrency` above 1 only if your account allows parallel backtests. If the account's
limit is lower than the sweep's concurrency, the first extra submissions are refused,
and the sweep then holds itself to what the platform accepts (above). In a simulation
of 73 strategies at concurrency 10 with an account limit of 3 and 250-650 s backtests
(`tests/test_sweep_concurrency.py`), every candidate completes, about 12 POSTs are
refused in the whole run (7 in the first burst, then the probes; one POST per
refusal, because the client does not retry a refused submission), and the run
takes about as long as the backtests spread over 3 slots. The WARNING lines and
`capacity_refusals` show the refusals.

## 4. Backtest data and timing (observed)

| Item | Observation |
|---|---|
| Instrument | SPX 0DTE only. `ctx.option(strike, type)` takes no expiry. Strategies that hold to a later expiry cannot be expressed. `samples/strategies_import.json` lists 28 such sources as excluded, category `multi_dte`. |
| Session range | Starts 2022-06-16. The end moves forward as the platform adds sessions. Earlier runs covered 1,046 sessions to 2026-12-11. The 2026-12-21 baseline covered 1,051 sessions to 2026-12-18 (`tests/fixtures/live_baseline_sessions.json`). |
| Cached runs and a growing range (Code) | A cached run is not refreshed when the platform adds sessions. The cache rule (`is_cache_hit` in `backend/optimizers/manager.py`) has no coverage or date check. A run stored at 1,046 sessions is still served after the range reaches 1,051. Set `overwrite_existing` on the sweep to re-run it. |
| Duration | About 90 s per full backtest at concurrency 1. The baseline took 90.9 s from submission to completion, measured with 10 s polling. At that rate a 100-candidate sweep at concurrency 1 takes about 2.5 hours. |
| Starting capital | $100,000 in the baseline run. |
| Half-days | The data includes early-close sessions such as 2022-11-25. On those days `ctx.session_close()` is 13:00 (documented). |

## 5. Starlark runtime: what the generator relies on

The rules below are documented in
[`platform_starlark_examples.md`](reference/platform_starlark_examples.md) unless they are
tagged Observed, Code or Inferred, or cite a page ("Documented (/learn/orders)").
"Generator" means `backend/starlark_gen.py`, `backend/engine_parts.py` and
`backend/signals/entry.py`.

### 5.1 Language and size

- A restricted Starlark dialect: no imports, classes, f-strings or `try`/`except`. Nulls
  are compared with `== None` / `!= None`.
- No `while` loops. This comes from Starlark itself, and the generator's docstring lists
  it with the platform rules. The examples page does not say it.
- The reference compares floats with `ctx.cmp(a, b)`. That is its convention, not a
  rule: the reference also uses plain operators (`if d < 0.0`, `tick = 0.10 if prem >= 3.0`),
  and so does the generated code (`now >= c.hour * 3600 ...`). The generator uses
  `ctx.cmp` for most float comparisons.
- Reading an unseeded state key raises and kills the tick. That every runtime error in a
  callback kills the tick is Inferred from this; the harness models it that way.
- **Source size.** The platform's cap is 128 KB: "At most 128 KB of source." (Documented
  (/learn/strategy-code); /learn/api/strategies lists "the 128 KB size cap" first among
  Validate's checks). The generator keeps its own, stricter **24 KiB limit** (24 x 1024 =
  24,576 bytes) and refuses code above it (`MAX_CODE_BYTES`). The 24 KB figure has been in
  `backend/starlark_gen.py`'s docstring since the project's first commit (2026-12-15), among
  the rules it attributes to the strategy-code page, and these notes used to say the limit came
  from that page. The page as read on 2026-12-24 says 128 KB, and no copy of it that says 24 KB
  was kept, so the 24 KiB is the generator's own rule; "the limit" and "24 KiB" in these notes
  mean it. The generator counts the header as if the strategy id were 64 characters long, so
  whether a definition fits never depends on its id. The 81 canonical strategies generate
  between 7,095 and 21,322 bytes (about 6.9-20.8 KiB) with the shipped market data; the ones
  with bundled data grow as it is refreshed. Code with the BREAKEVENS pair window or the ATM IV
  gate that is over the limit is generated in compact form (see "Size" under the step budget
  below).
- **Step budget** (Observed, 2026-12-23). Validate runs the code, and a callback that
  executes too many steps is refused: `400 invalid_source`, "build_entry: strategy step
  budget exceeded: Starlark computation cancelled: too many steps". The wording is
  starlark-go's (`Thread.SetMaxExecutionSteps`, about one step per bytecode instruction;
  Inferred). The limit itself is not documented. The canonical `zero_dte_breakeven_ic`
  was refused: its SHORT_EM_RULE BREAKEVENS builder scanned the whole chain for the wing of
  every candidate short, so its work grew as candidates x chain rows. The other 80
  canonical strategies passed. The generator now keeps each builder to a few passes over
  the chain: the BREAKEVENS search sorts each side once, bisects for the nearest strikes,
  and takes every candidate's wing from one window that moves out with the candidates and
  passes each row once, for every wing method and cap (`backend/engine_parts.py`,
  "SHORT_EM_RULE BREAKEVENS: the search, linear in the chain"). Before this, a wing under
  MAX_SPREAD_WIDTH was walked out to the cap from every candidate (DELTA / PREMIUM wings:
  candidates x cap / strike spacing rows; up to about 407,000 modelled steps at cap 600,
  VIX 80 at spot 5,000: an 86-point move on the harness' chain), and a WIDTH wing out to its
  width. A two-sided search (ic, short_strangle) also scored every put candidate against every
  call: candidates squared, about 65 steps a pair. It now scores, for each put, only the calls
  that can still be picked (two lower bounds on a pair's score, checked against the best pair
  so far and the farthest pair; `PAIR_WINDOW`), so it too is linear in the candidates. It
  picks what the full scoring picked (a differential test on random, tied and near-tied
  candidates) while `ctx.cmp`'s tolerance times the number of pairs stays below 0.01.
  `starlark-pyo3` cannot count steps, so `tests/starlark_steps.py` instruments the code
  with a cost model of starlark-go's count (harness `count_steps` / `max_steps`).
  `tests/test_strategy_step_budget.py` keeps every canonical strategy's costliest callback
  under 200,000 modelled steps on a 401-strikes-per-type chain. On that model the costliest
  strategy that passed live costs 115,228 and the refused builder at least 375,476. Caveat:
  that strategy, `ccs_iv_rank_breakout`, placed no order on Validate and traded on no live
  session (sections 2.4 and 7), so its entry has not run on the platform. Of the strategies
  that traded live under their canonical id, the costliest on today's code is
  `lib_dadley_flytrap` at 55,754 (706 live trades; then `short_strangle_0dte` 55,560 and
  `whisper_benchmark_1330_ic` 55,487). `pcs_30_60_0355` / `_0356` cost 63,595, but they
  traded live only as `ira_pcs_30_60_0355` / `_0356` (1,036 / 1,019 trades), generated on
  22 December from another import file, and that code is not shown to be today's.
  With the ATM IV read inside its window, `ccs_iv_rank_breakout` costs 116,784 at its entry
  tick; its first live run will show which side of the budget that is. The
  same file holds BREAKEVENS with DELTA / PREMIUM wings (uncapped, cap 300, cap 600; up to
  VIX 80), 600-point WIDTH wings and a DELTA / WIDTH pair below 115,228 at SHORT_EM_PCT 100
  (at most 107,702), and every wing setup below 200,000 at SHORT_EM_PCT 200 and 300 (the
  catalog's maximum; at most 172,674). These maxima hold for the harness' chain (5-point
  strikes, 401 per type, no skew), not for every chain: with a put skew of 0.02 the costliest
  setup at SHORT_EM_PCT 100 measures 117,694, just over 115,228; on 601 strikes per type it
  measures 135,244 at SHORT_EM_PCT 100 and 207,142 at 300 (4 of the 18 setups over 200,000),
  where `ccs_iv_rank_breakout`'s builder costs 171,496 instead of 114,196 (Inferred: the line
  and the costs both grow with the rows; the chain Validate uses is Unknown).
  Expected move (Inferred, from the model): the harness prices its chain in calendar minutes,
  so its `ctx.expected_move()` (the ATM straddle) at 09:35 at spot 5,000 is about 17 points
  at VIX 16 and 86 at VIX 80 (0.34% / 1.7% of spot); a real 0DTE SPX straddle at the open is
  nearer 0.8% at VIX 16. A figure in this section labelled with a VIX at spot 5,000 is such a
  small move. The budget tests therefore also probe at the bundled data's levels (7,349.16,
  the 2026-12-21 close, and its high, 7,818.93) on a chain priced in trading time (252
  sessions of 390 minutes): at 7,349 about 44 / 62 / 110 / 165 / 220 / 294 points at VIX
  12 / 17 / 30 / 45 / 60 / 80 (47 to 312 at 7,819). The maxima above are over both. At those
  levels the canonical builder costs 39,403 to 76,960 (the most at VIX 80, a 312-point move);
  at SHORT_EM_PCT 300 and VIX 80 the shorts sit 880 to 940 points out, 180 to 190 candidates
  a side. Scoring every pair, the canonical builder cost 317,426 at SHORT_EM_PCT 100 and VIX
  80 at 7,349 (over the line) and up to 2,496,652 at SHORT_EM_PCT 300. Since 2024 the
  bundled VIX closed at 30 or above on 16 of 746 sessions and at 45 or above on 3 (its high:
  82.69, 2020-03-16).
  Size: next to the scan form it replaced, the window code makes a BREAKEVENS definition
  larger: one-sided spreads by 209 to 247 bytes with a WIDTH wing and by 23 to 48 with a
  DELTA / PREMIUM wing; an ic or short_strangle by 778 to 822 with DELTA / PREMIUM wings on
  both sides, 959 to 1,023 with WIDTH wings and 1,351 to 1,381 with WIDTH on one side and
  DELTA / PREMIUM on the other (each two-sided builder carries the 1,005-byte pair window).
  The canonical `zero_dte_breakeven_ic` generates 13,966 bytes; of 343 combinations (341
  generate; the two with a PREMIUM strangle wing are refused) the largest, a dual-side ic +
  short_strangle, is 19,241. Both carry a profit target without `CLOSE_SHORT_ONLY`. Deciding
  and closing exits at the bid/ask (section 5.7) made them 1,935 and 1,914 bytes larger
  (11,987 and 17,283 before), and spelling out the actions of the closing legs `_natural`
  builds (section 5.4) 44 more. Earlier the monitored
  target had made them 1,269 and 692 bytes smaller: while it rested they were 13,256 and
  17,975 bytes, and that combination 16,536 under the scan form.
  Compact form: code with the pair window that is over the 24 KiB limit is generated in
  compact form (`compact_code` in `backend/starlark_gen.py`). Inside its functions the
  comments and blank lines are left out and each indent is halved (2 spaces a level); every
  top-level line (the header blocks the Code view explains, the settings, the data tables)
  stays, and a header line says the code is in compact form. Neither a comment nor an
  indent's width is part of a Starlark program: the tests check the same tokens (an indent's
  width aside) and the same syntax tree, and in the harness the same orders, end states and
  step counts on the random chains of the scan-form differential, at every market state and
  over whole sessions. Whether the platform treats the compact form alike is Inferred from
  the Starlark language, not observed: no compact program has been sent to Validate. Code
  with the ATM IV gate (`IV_SOURCE` `ATM_0DTE`, section 5.5) takes the compact form over the
  limit too: its Black-Scholes solve made such code about 2.4 KB larger than the
  approximation it replaced, and the compact form keeps what fitted then within the limit (an
  ORB iron condor with the ATM IV, a daily SMA and every exit: 23,322 bytes with the
  approximation, about 25.7 KB with the solve and its comments, 21.2 KB compact; with an IV
  rank as well, refused before, 22.5 KB compact). Code with neither keeps its comments and is
  refused over the limit, as before.
  No generated code scores every put x call pair. Until this change a definition the window
  pushed over the limit silently got the loop that did: a bundled EMA crossover with a
  BREAKEVENS ic, the ITM % stop and a VIX cap took 24,475 bytes that way (25,482 with the
  window and comments; 21,365 in compact form), and that loop cost up to 419,988 modelled
  steps with its VIX cap of 30 at SHORT_EM_PCT 300 and 2,496,652 without one (the window:
  81,481 and 157,254). The compact form always has room for the windows where that loop had
  room. Compacting saves bytes on every line inside a function and adds only its header
  line, and the functions every such program holds save more on their own than the windows
  and that line add: the search's helpers and the builder for one window (99 to 223 bytes
  more over every wing setup); with two windows (only a dual-range ORB with two different
  two-sided builders) also the dual entry's tracking (295 to 419 more). In all, the smallest
  such programs save 2,241 bytes (one window) to 3,662 (two), the EMA crossover above 4,117.
  Of 720 definitions near the limit (bundled EMA crossover with a
  BREAKEVENS ic or short_strangle and other exits, gates and wings; dual-range ORBs with
  two windows) the generator before this change scored every pair in 39 and refused 680;
  now all 720 keep the window (719 in compact form). On the data plus six months of
  synthetic sessions (130 market days, about 820 bytes more for an EMA crossover), 5 are
  refused now and 718 were refused before (none that fitted before is refused now).
  Near the limit a one-sided BREAKEVENS spread that generated under the scan form can still
  be refused ("Generated code exceeds the 24KB limit"): its wing window takes 23 to 247 bytes
  more than the scans it replaced, and code without the pair window is not compacted. An ic
  or short_strangle builder grew by at most 1,381 bytes (above), less than compacting saves
  (at least 2,241), so one that fitted under the scan form fits now (Inferred from those
  figures; the scan form was not regenerated for this).
  A market data refresh regenerates the saved strategies with bundled data the same way:
  one pushed over the limit takes the compact form, and one over in compact form too keeps
  its previous code (with the older data) and the refresh lists a warning, shown in the
  Market data panel: "The saved strategy '...' still shows its previous code: Generated
  code exceeds the 24KB limit (...)".
  Chain-size assumption: the line's placement holds for any chain size (both bracketing
  costs grow with the rows), but the claim that the new search fits the live budget holds
  only from some chain size up. Part of its cost does not depend on the chain (the run of
  candidates, their wings and the pairs scored grow with the expected move / strike
  spacing). Measured on 5-point chains against `ccs_iv_rank_breakout` (the costliest that
  passed): at spot 5,000, worst state VIX 80 (86 points), 22,379 vs 22,845 at 81 strikes per
  type, 25,525 vs 34,305 at 121, 31,925 vs 57,225 at 201, 47,685 vs 114,525 at 401: below
  from about 80 strikes per type (about 100 with DELTA / PREMIUM wings, whose window adds
  rows); at 7,349 in trading time at VIX 80 (294 points), 59,091 vs 56,896 at 201 and 62,211
  vs 68,356 at 241: below from about 230. The chain size Validate uses is not documented; a
  real 0DTE SPXW chain lists several hundred strikes per type.

### 5.2 Skeleton and hooks

- `PLATFORM_ENTRY_WINDOW = {"start": "HH:MM", "end": "HH:MM", "days": [...]}` sits at module
  level. `days` is optional (Monday=0 .. Sunday=6). The platform opens no trade before
  `start`, at or after `end`, or on an excluded weekday.
- The earliest time on the platform is 09:31: the project owner states it (December 2026; it is
  not in `docs/reference/` and this project has not probed it).
- The generator keeps windows within 09:31-15:59 and reads 09:30 as 09:31 (Code,
  `backend/signals/schedule.py`). It writes `days` only when the weekdays are not Monday-Friday.
  No canonical strategy or sample writes a time before 09:31. Before 09:31 the generated code
  reads only SPX, the VIX and their open and prior close (the session trackers, from the first
  tick). Builders run only through `ctx.open_trade`, inside the platform window. Outside them
  `on_tick` reads the chain only for open positions (the exits) and in the ATM IV gate, which
  waits for `ENTRY_TIME_START` and 09:31 (section 5.5).
- Hooks: `on_session_start(ctx)`, `on_tick(ctx)`, `on_order_filled(ctx, order)` and
  `on_session_end(ctx)`. The generator defines the first three.
- Some entries must follow the session from its first tick: opening ranges, candles,
  intraday indicators, and today's high or low. For these the generator opens the platform
  window at 09:31 and checks `ENTRY_TIME_START` / `ENTRY_TIME_END` itself, end exclusive.

### 5.3 Ticks and time

- The reference says `on_tick` fires every second. It also warns that ticks per minute vary.
  The generator never counts ticks (Code):
  - candles are clock-aligned buckets, closed by the first tick of the next bucket;
  - stop and trail sensitivity (WhisperTrades' consecutive 10-second checks) is measured on the clock;
  - an exit is requested again on the clock, after 60 s (`EXIT_RETRY_S`);
  - a `CLOSE_SHORT_ONLY` loss exit escalates on the clock, after 120 s (`EXIT_ESCALATE_S`).

  The harness runs the generated code at both 1 s and 60 s cadences.
- `ctx.between(a, b)` is half-open: from `a` up to, but not including, `b`. The generator does
  not call `ctx.between`. Every window uses the minute of day from `ctx.now()`, end exclusive,
  so an inverted window cannot reach the platform.
- `ctx.session_close()` is 16:00, or 13:00 on half-days (documented). It "Returns the time the
  session closes, as a time value" (Documented (/learn/strategy-code); its example reads
  2025-06-16T16:00:00-04:00), as `ctx.now()` returns "a time value with .hour, .minute and
  .second fields"; `docs/reference/` gave no type. The generator reads it as a Time (`.hour` /
  `.minute`) to bound every exit's escalation deadline at 60 s before the close
  (`ESCALATE_BEFORE_CLOSE_S`, section 5.7) and for the ATM IV gate's time to the close
  (section 5.5). If the value has no `.hour`, the code falls back to
  `ctx.minutes_to_close() <= 1` (Code). That function returns "the number of whole minutes
  between the current tick and the session close, rounded down" ("90 seconds left returns 1";
  Documented (/learn/strategy-code)), so the fallback holds from under 120 s before the close,
  earlier than the 15:59:00 the time value gives: on 1-s ticks from 15:58:01, up to 59 s
  sooner (Inferred). 79 of the 81 canonical
  strategies call `ctx.session_close()`: 52 in `_late` (the exits without `CLOSE_SHORT_ONLY`),
  the 26 with `CLOSE_SHORT_ONLY`, and `whisper_iron_condor_narrow_135pm` only in the ATM IV
  gate; `lib_0dte_call_orb_high` and `whisper_call_debit_1000_up03` call neither function
  (Code).
- Graduated exit steps (`GRADUATED_TP` / `GRADUATED_SL`) count minutes on the clock from the
  entry fill the code records (`ctx.now()` when the fill arrives). Step i is in force while
  m(i-1) < minutes <= m(i), with m(0) = the fill. A position filled at 10:01 with
  `GRADUATED_TP=(30,50),(60,25)` takes profit at 50 % or more through 10:31:00, then at 25 %
  or more through 11:01:00. After the last step there is no graduated level; under
  `graduated_sl` the code falls back to `STOP_LOSS_PCT`, when set (Code,
  `backend/engine_parts.py`). The steps are emitted latest minute first, and the loop keeps
  the last step whose minute has not passed, so the code needs no `break`. Stop steps are
  negative fractions of the entry premium, compared as they are with the profit fraction of
  either book: credit `(prem - cost) / prem`, debit `(-cost - prem) / prem`. Breaking change:
  steps used to apply from their minute on; such definitions (a step at minute 0, a positive
  stop step) are now refused with an explanation.
- `EXIT_TIME` and the stop windows (`EARLIEST_STOP_TIME` / `LATEST_STOP_TIME`) are clock
  times. On a half-day, an `EXIT_TIME` after 13:00 never fires, and the position is held
  to settlement.
- SPX is cash-settled. A position still open at the close resolves at the settlement print.
  No exit code is required.

### 5.4 Entries

- `ctx.open_trade(label, builder)`. The label is a latch: calling it on every tick opens at
  most one trade per label.
- That the latch resets each session is Inferred from trade counts: strategies with constant
  labels trade on most of the roughly 1,050 sessions (Observed).
- The generator does not rely on the latch alone (Code). Before every `ctx.open_trade` it
  checks `ctx.trades()` for the label. `_slot_free` does this for the sequential slots, and
  `_count` picks the dual-side ORB's next unused label (`backend/starlark_gen.py`,
  `backend/signals/entry.py`).
- The generator writes only constant labels: `primary`, `primary_2` .. `primary_5` for
  `MAX_DAILY_TRADES` sequential slots, and `lower`, `lower_2` .. / `upper`, `upper_2` ..
  for the dual-side ORB.
- A builder returns `[legs, ctx.snap_to_tick(price), "credit" | "debit"]`, or `None` to skip
  that tick. Builders are pure: no orders, no logs, and no access to `ctx.state` (even reading
  it is banned). A net premium of zero or less means bad chain data, so the builder skips. It
  never flips the effect.
- The generator prices every entry at the net mid of its legs (Code). That price is where the
  entry starts, not a fixed limit: "The price your builder returns is where the entry starts,
  not where it must stay: while the order works, the platform re-prices it toward the market,
  and an entry it has to submit again is priced from the market of that moment" (Documented
  (/learn/strategy-code)); /learn/backtesting says instead that every order "goes in at the
  same spread-aware starting price a bot gives it", and which of the two a builder's price
  gets is not stated (section 6). The platform concedes a tick at each interval up to a 4-retry cap,
  then follows the market without conceding more, and withdraws the entry when the window
  ends (section 5.7). An optional fourth element, `worst`, bounds all of it: "the most
  unfavorable net price you accept: the most you pay for a "debit", the least you collect for
  a "credit""; "Every order of that entry is clamped to worst" (the first placement, each
  re-price and each re-submission), "so a debit entry never fills above it and a credit entry
  never fills below it"; "For a fixed limit that is never re-priced past your own price, return
  the same number as the price and as worst". Past the bound the order rests at it and is
  withdrawn at the window's end (`not_filled`); a debit bound below $0.05 is placed at one tick
  (Documented (/learn/strategy-code)). The generator returns no `worst`, so a credit entry can
  fill below the net mid and a debit entry above it, and a builder's `PREMIUM_MIN` /
  `PREMIUM_MAX` check bounds only the price the entry starts at: "A check in your builder ...
  decides only whether to build the trade at that moment", "it does not stop the platform
  re-pricing an order it has already placed; worst does". The exits measure from
  `trade.entry_fill_price`, the price the entry filled at (Code).
- `ctx.leg(option, action, quantity)`. The examples page uses bare `"buy"`/`"sell"`, for
  entries and for closes. The known-working ORB uses `"sell to open"`, `"buy to open"` and
  `"buy to close"`, and it validates and runs, so both forms are accepted (Observed). The
  strategy-code page says so: "The long spellings still work. "sell to open", "buy to open",
  "buy to close" and "sell to close" are accepted everywhere they always were, and they always
  will be. What they may not do is contradict where they sit: a leg spelled to close returned
  from a builder is refused, and so is an opening leg passed to a close." It asks for a literal:
  "Write the action as a literal string. Not a value assembled from pieces ... the checks a save
  runs read the action out of your code, and a spelling they cannot read is one they cannot
  place." And "What you read back is always the long spelling": `order.legs[i].action` in
  `on_order_filled` and the legs of `ctx.open_orders()` "name the action in full" (Documented
  (/learn/strategy-code)). The generator uses bare `"buy"`/`"sell"` in its builders and spells
  out `"buy to close"` / `"sell to close"` for the closing legs `_natural` builds (section
  5.7), which are made outside the exit call. Every action it writes is a literal (`_natural`
  picks between two `ctx.leg` calls, not between two strings), and it never reads an action
  back (Code).
- With bare actions, the platform takes open or close from where the legs go: a builder's
  legs open, an order's legs close (""buy" and "sell" are resolved by where the leg is used, so
  a leg that sits in neither a builder nor a close is refused", "and so is one list that mixes
  opening and closing actions"; Documented (/learn/strategy-code), "What a save enforces").
  Validate enforces it (Observed, 2026-12-24): bare
  `"buy" if s else "sell"` in `_natural`, whose legs also price the exit decision, was
  refused with `invalid_source`: '"buy"/"sell" on a leg means "to open" inside a trade's
  builder and "to close" in a take-profit or stop-loss order, and this leg is in neither
  place ... (a helper may do it, if the builder or the exit call is its only use), or spell
  the action out: "sell to open" / "sell to close"'. The test
  `test_every_leg_action_is_one_the_platform_can_tell_apart` (tests/test_starlark_gen.py)
  applies this rule to the generated code. It is conservative, stricter than the platform: it
  also flags the page's own template, which "passes every check above as it stands" (its
  `_take_profit` passes `action = "buy" if leg.direction == "short" else "sell"` to `ctx.leg`,
  in a helper whose list goes straight into the take-profit), so a form it flags is not thereby
  one Validate refuses. It does not check the other two refusals (one list that mixes opening
  and closing legs, a long spelling that contradicts where it sits); the generated code has
  neither (checked once, December 2026, not by a test). The harness does not model the rule.
- Contract counts are fixed. Strategies have no account or buying-power reads.
- Naked shorts are refused. Every short leg needs a long wing.

### 5.5 Market data

| Call | Returns (documented) | Generator use |
|---|---|---|
| `ctx.spx()` | current SPX, `None` without data | yes |
| `ctx.spx_open()` | today's open | move from the open, opening gap |
| `ctx.prev_spx_close()` | close of the previous recorded session | move from the prior close, opening gap. No entry when it is `None` or <= 0. |
| `ctx.spx_change_pct()` | change from the open, as a decimal | no |
| `ctx.vix()` | current VIX, `None` for about the first 30 s | VIX filters |
| `ctx.vix_open()`, `ctx.prev_vix_close()` | today's VIX open, previous VIX close | `vix_open` for the VIX-move gate |
| `ctx.expected_move()` | option-implied move in points, `None` early | no |
| `ctx.option_chain()` | The API list says "sorted list of strikes". The examples iterate rows with `strike`, `option_type`, `mid` and `delta`. `None` when the tick has no chain. The code follows the examples. | wing search by premium or delta; short strikes within `SHORT_*_DELTA_MIN` / `_MAX` (`_bounded_strike` in `backend/engine_parts.py`) |
| `ctx.option(strike, type)` | `bid`, `ask`, `mid`, `delta` for that strike, or `None` | yes; `bid` / `ask` price every exit decision and close (the natural price, section 5.7) |
| `ctx.find_strike_by_delta(type, abs_delta)` | int strike, or `None` | short strikes |
| `ctx.atm_strike()`, `ctx.find_strike_by_offset(type, points)` | nearest listed strike; strike a given number of points from spot | `atm_strike` only (builders, the ATM IV gate) |
| `ctx.now()`, `ctx.session_date()` | clock time (a Time with `.hour`, `.minute`, `.second`, `.weekday()`); session date | clock windows, session key |
| `ctx.session_close()` | 16:00, or 13:00 on half-days, "as a time value" (Documented (/learn/strategy-code)) | every exit's escalation deadline (`_late`, and under `CLOSE_SHORT_ONLY`); the ATM IV gate's time to the close |
| `ctx.minutes_to_close()` | "the number of whole minutes between the current tick and the session close, rounded down" ("90 seconds left returns 1"), negative after the close; "Test <= n, never == n" (Documented (/learn/strategy-code)) | the escalation deadline and the ATM IV gate's time to the close, only when `session_close()` has no `.hour` |

Delta is the only greek. Instrument handles carry identity only (`strike`, `option_type`,
`expiry_date`).

The platform does not provide:

- daily history (no daily bars);
- IV rank, a VIX percentile, or per-option implied volatility;
- gamma, theta, vega, open interest or GEX;
- volume, VWAP or the order book;
- news, earnings or an economic calendar;
- account or portfolio data such as beta weight.

How the generator handles these gaps (Code):

- EMA, SMA and RSI are intraday only, built from 1-minute closes sampled into `ctx.state`.
- The `gex` and `beta` entry models are marked unavailable, and definitions that use them are rejected.
- Event blackouts (FOMC, CPI, NFP, OpEx) work because the generator writes the dates into the
  code from `backend/signals/economic_calendar.py`. The FOMC, CPI and NFP dates cover
  2022-01-01 to 2027-12-31. OpEx days are computed through 2027-12-31.
- Outside that coverage a blackout cannot be honoured, and the code fails closed by default.
  With `OUTSIDE_EVENT_CALENDAR=SKIP_SESSION` (the default) the session is skipped. With
  `TRADE` it trades without the blackout. Either way the strategy logs `event_calendar_gap`
  once per session. Validation warns while the coverage ends within 90 days
  (`CALENDAR_WARNING_DAYS`), so from early October 2027 every FOMC, CPI or NFP blackout gets
  this warning. A blackout of N days before an event cannot be honoured for the
  last N days of the coverage, so the covered span ends N days earlier.
- `samples/strategies_import.json` lists 5 sources excluded for missing data (`platform_data`):
  four need GEX, one a beta weight.
- The IV level with `IV_SOURCE` `ATM_0DTE` is computed from the chain in the code (below). The
  IV rank is a VIX proxy over bundled closes (below).

The ATM IV (`IV_SOURCE` `ATM_0DTE`; Code, `ATM_IV_HELPER` in `backend/signals/entry.py`):

- What. WhisperTrades' IV is the "Current at-the-money IV of the target option chain, not the
  IV of actual strikes", calculated with "Whispertrades' own formula (Bisection method)" on the
  "actual time to expiration rather than whole days"
  (`whispertrades_docs/WHIPERTRADES_BOT_CONFIGURATION_GUIDE.md`, Volatility Filters). The
  generated `_atm_iv` is the Black-Scholes implied volatility of the ATM straddle (call mid +
  put mid at `ctx.atm_strike()`) with the real SPX and strike, so the intrinsic value of a
  strike off spot is priced, and the time is the seconds to `ctx.session_close()` over
  365 x 86,400 (calendar time), or `ctx.minutes_to_close()` when the close has no `.hour`.
  Where it can differ from theirs (Inferred; their formula is not published): it is the IV at
  the nearest listed strike, an actual strike (about the vega-weighted call and put IV there),
  where theirs is "not the IV of actual strikes" (presumably taken at the money itself); the
  difference is the skew over at most half a strike step. It also assumes no rate or
  dividend, a 365-day year and expiry at the session close (16:00, 13:00 on a half-day).
- How. Newton's method on the straddle price, from a start at or above the price curve's
  inflection point; the first step can land below the root (by up to about 1 %), and the
  iterates then climb back to it. It stops at a relative 1e-10 within 20 iterations
  (`ATM_IV_MAX_STEPS`). Over 60,000 random tick-rounded ATM quotes (SPX 3,000 to 7,500, 1 to
  390 minutes, IV 5 to 300 %) it took at most 8, never failed, and stayed within 2.8e-9 IV
  points of a bisection. WhisperTrades names bisection; both solve the same equation, and the
  tests hold the code within 1e-6 IV points of an independent bisection (`atm_iv_reference`
  in `tests/starlark_harness.py`). Breaking change: the approximation this replaces
  (Brenner-Subrahmanyam on calendar time) ignored the strike's intrinsic value, so it read
  high whenever spot sat between strikes.
- No IV means no entry on that tick, never an error: `ctx.option_chain()` is `None`
  (documented "None when the tick has no chain data"; checked first, as every builder checks
  it before reading the chain, these strategies' own builders included), or there is no SPX,
  no ATM strike, a missing quote or mid, under a minute to the close, a straddle at or below
  its intrinsic value or at or above spot + strike, or no convergence. `ctx.option_chain()` is
  called on each read until the session's first tick with a chain, then not again that
  session (`ctx.state["iv_chain"]`): it returns the whole chain, and a strategy whose IV stays
  out of its band would otherwise build it on every tick of the window. The IV does not depend
  on `ctx.expected_move()` ("None early"): no strategy that traded live has called it, so how
  long it stays `None` is unknown.
- When. Only inside `ENTRY_TIME_START`..`ENTRY_TIME_END` (end exclusive) and never before
  09:31, after the open positions have been managed and after every other entry gate, and
  only while a position can still open: once the day's positions have all opened
  (`MAX_DAILY_TRADES`, or a dual-range plan's caps) the gate returns before the chain. Right
  before the read, `ccs_vix_iv_dual_filter` (window 09:45-15:59) checks `if _min(ctx) < 585:`,
  `if _min(ctx) >= 959:` and `if nt >= 1:`. `PLATFORM_ENTRY_WINDOW` is unchanged. The gate
  used to read the chain from the session's first tick (section 7), then on every tick of
  the window, beside the day's open position too.
- Residual: a window that opens at 09:31 (the catalog's default `ENTRY_TIME_START`). The
  first tick (09:31, as the owner states) is then inside the window, so no clock check stops
  the read and `ctx.option_chain()` is the only protection. If the platform's chain reads
  failed at 09:31 while `ctx.option_chain()` still returned a chain, such a strategy would
  lose that session as the IV strategies did (Inferred; harness: `OpeningHarness` with
  `sentinels=()`). Builders do read the chain at 09:31 live: `whisper_benchmark_0931_ccs` and
  `_pcs` traded on 1,007 and 1,004 sessions. The canonical IV strategies open their windows
  at 09:45 and 13:35.
- Scale (Inferred from arithmetic in this project's investigation, not measured on quotes).
  Intraday this IV reads about 2 to 2.3 times the VIX: a session carries about a 21st of the
  30 days of variance the VIX prices, about 78 % of it in the 390 trading minutes, and
  calendar time counts those minutes as 390 of the day's 1,440. So `IV_MIN` / `IV_MAX` with
  `ATM_0DTE` work on that scale: VIX 20 is an IV near 40 to 46. The harness'
  `BlackScholesChain` prices at sigma = VIX in calendar time, so there the IV reads the VIX;
  `IntradayVolChain` prices at 2.2 x. On that chain the canonical caps bind near VIX 22.7
  (`ccs_vix_iv_dual_filter`, `IV_MAX` 50) and 16.8 (`whisper_iron_condor_narrow_135pm`,
  `IV_MAX` 37), and `ccs_iv_rank_breakout` (IV 15 to 40, so VIX below about 18.2, with an IV
  rank of 30 to 90) leaves a narrow band. Over 1,154 bundled days (section 7) the three enter
  on 33, 972 and 349 sessions on that chain, against 323, 1,047 and 546 with IV = VIX.
- Cost. Bytes: the gate (the solve, `_min`, the clock and room checks, its settings) takes
  about 3.3 KB of the 24 KB (3,307 bytes in `ccs_vix_iv_dual_filter`), 2,413 more than the
  approximation; code it puts over the limit takes the compact form (section 5.1). Modelled
  steps: a read costs 1,134 to 3,498 on the harness chains (median 1,538 on the 2.2 x chain,
  1,915 on the plain one), in at most 8 Newton iterations; one that does not converge runs
  all 20 and costs up to 8,198 (seen only in the last two minutes, with one side quoted at 0).
  The approximation cost about 450 to 500. The worst callback of each strategy is its entry
  tick: 116,784 (`ccs_iv_rank_breakout`), 29,621 (`ccs_vix_iv_dual_filter`) and 57,902
  (`whisper_iron_condor_narrow_135pm`), 1,556 more than with the approximation. After the
  entry a tick costs a median 753, 251 and 687 steps (1,176, 666 and 1,121 with the
  approximation, which was read on every tick).
- IV rank. WhisperTrades' IV rank is "where the underlying's current IV sits within its range
  over the prior year (0-100)". Ours (`IV_RANK_MIN` / `_MAX`) is a proxy: the live VIX within
  the lowest and highest VIX close of the 252 market days before the session, bundled into the
  code, not clamped to 0-100. It ranks the VIX rather than this IV, and closes rather than
  intraday readings, so the two ranks differ. It is unchanged.

### 5.6 The book and units

- `ctx.trades()` returns this session's trades. Statuses: `working`, `open`, `closing`,
  `closed`, `stopped`, `not_filled`. The terminal ones are `closed`, `stopped` and
  `not_filled`. A resting take-profit does not change a trade's status.
- Option prices are per share; multiply by 100 for one contract. `t.unrealized_pl`,
  `t.realized_pl` and `p.unrealized_pl` are already dollars.
- `ctx.net_mid(t.legs)` is the per-share cost to close one unit of the trade, so it compares
  directly with `t.entry_fill_price`. A debit book's value is `-ctx.net_mid(legs)`.
  Pass one trade's legs at a time.
- Tick grid: $0.05 below $3.00, $0.10 from $3.00 (`ctx.snap_to_tick`).

### 5.7 Orders and exits

- A trade has at most one resting close: `ctx.take_profit_order(trade, legs, price, effect)`
  or `ctx.stop_loss_order(...)`. Each returns `None` when refused ("a second one while the
  first is still working is refused", Documented (/learn/strategy-code)). Every other exit is a
  condition checked on each tick that hands the trade to `ctx.close_trade(trade, reason)`,
  or `ctx.liquidate(reason)` for all trades. The generated exits are such conditions; they
  close with a marketable `take_profit_order` first (below).
- A strategy has no market, stop or stop-limit order function: "Limit orders only. A
  resting close is a limit at a price you name; there is no market order and no
  stop-triggered order type" (Documented (/learn/strategy-code)). A replace is not in that
  page's list of ctx members; /learn/api/strategies mentions `ctx.replace` once, in passing
  ("ctx.replace of it cancels the replacement order its second argument already placed and
  returns None", about the one-tick sale of a long with no bid), so one seems to exist, but
  its signature and semantics are not documented (Not stated). The code does not call it. It does have a cancel for its
  own resting closes, `ctx.cancel(order)` (Documented (/learn/strategy-code); section 6);
  `docs/reference/` lists none, and the code, written assuming there was none, does not call
  it. Entry retries and the chase are the platform's, not the strategy's: "You do not retry
  it, chase it, or cancel it" (/learn/strategy-code, of an entry).
- How the platform fills and works orders (Documented: "This is identical in practice, live
  trading, and backtests", /learn/orders; "A strategy's results work their orders the same
  way", /learn/bots):
  - The price is a start. "The price a strategy asks for is the trigger, not the price its
    order ends up carrying: every order goes in at the same spread-aware starting price a bot
    gives it, is re-priced toward a fill on the same cadence", "entries rebuilt from the
    current market, exits chasing until they close" (/learn/backtesting). The start is "deeper
    inside a wide spread, right at the market on a one-tick spread", and an order that has not
    filled is "then re-priced one tick at a time toward a fill" (/learn/bots).
  - Entries are "patient" and "capped": a tick at each interval, "re-priced from the current
    market each time", up to a "4-retry cap"; "past it the order simply stops conceding price
    while it keeps following the market. What ends it is the strategy's own entry window: when
    the window closes, an entry that still hasn't filled is withdrawn" (/learn/bots). `worst`
    clamps every step (section 5.4). The entry cadence's default is not stated.
  - Exits are "relentless" and "uncapped": a closing order "Retries a tick down every interval,
    whatever the market does"; "a stop-loss retries faster than a take-profit (5 vs 10 seconds
    by default)", and "a stop-loss close whose market has run through its price for three
    straight seconds is filled at the market by the engine itself" (/learn/bots). "Results
    always use the platform's default re-pricing cadences" (/learn/backtesting).
  - When a limit fills, and at what price (/learn/orders). "Priced at or past the far side of
    the market", a debit at or above the ask or a credit at or below the bid, "it fills at once:
    at the ask (or the bid) when you place it, so it never pays more than the market is
    asking"; a multi-leg order's far side "is the combo's net natural: the net ask for a debit,
    the net bid for a credit". "Inside the market, it fills at once at your price if, when you
    place it, it is above the mid plus your slippage (below the mid minus it, for a credit).
    Otherwise it rests until the mid plus slippage (minus it, for a credit) reaches your price
    and holds there for three seconds, then fills at your price". Any other fill is at the
    limit's own price, "never the better price the market moved to for an instant". A
    multi-leg order is atomic: "all legs fill together or none do". On a crossed quote "a limit
    order rests instead of filling at once".
  - Slippage is one per-account setting, a multiple of $0.05 up to $1.00 ($0.05 for new
    accounts), "never more than the distance from the mid to the far side of the market"; "A
    limit at or past the far side is not affected at all". What the market has to reach is a
    reference price: "the mid, unless the bid/ask is exactly one tick wide (then the natural
    price), or the spread is an odd number of ticks (then the mid rounded one tick toward the
    market maker ... up for a debit, down for a credit)", taken on the combo's net price for a
    multi-leg order. A multi-leg net price "is always on the $0.05 tick, whatever the price",
    and "the platform moves a strategy's limit price onto the tick before it places the order
    ... a buy price down and a sell price up" (/learn/orders).
  - $0 bids. An order that sells a leg whose bid is $0 "does not fill, whatever its price and
    whatever its other legs", and no re-price step is taken while it lasts; "A leg you buy at a
    $0 ask is not affected". For a strategy's closes, "a take-profit or stop-loss leaves out a
    long whose bid is $0, and the platform sells that long on its own after the order fills"
    (/learn/orders), with "its own one-tick sell-to-close order", which "is never re-priced" and
    which neither the platform nor the strategy cancels; the trade "counts as closed, with the
    exit's reason, when the smaller order fills" (/learn/bots).
  - Not stated: whether a price at or past the far side is placed as it is (and so fills at
    once) or replaced by the platform's spread-aware start. The session log's
    `order_start_priced` rows ("the price an order went in at, and how wide the spread was",
    /learn/api/strategies) would show it; this project has not read them.
- Every exit is decided at the natural price (Code, `_natural` in the generated code): the
  position's cost to close counts each short leg bought back at its ask and each long leg
  sold at its bid, with the signs and quantities of `ctx.net_mid` (a debit book's value is
  its negation). A missing bid or ask, or one better than the mid, counts as that leg's
  mid. A leg without a quote or a mid makes the position unpriceable for that tick: the
  price-based exits (stop loss, graduated steps, trails, profit target, `PREMIUM_STOP`)
  wait, the time stop, `EXIT_TIME`, `SHORT_DELTA_STOP` and `ITM_STOP_PCT` still fire. So a
  target is reached later, and a stop sooner, than at the mids, by about half of each leg's
  spread.
- Without `CLOSE_SHORT_ONLY`, an exit closes the whole position with one limit,
  `take_profit_order(trade, legs, price, effect)`, for every leg held (buy the shorts, sell
  the longs) at that natural price rounded against us onto the tick grid: a credit book's
  cost to close rounded up (`"debit"`, at least $0.05), a debit book's value rounded down
  (`"credit"`). It is marketable when it is placed: where every leg has a bid and an ask it
  is at the combo's net natural, the far side, so by the rules above it fills at once at the
  net natural itself, no worse for the rounding; if the platform starts it at its own
  spread-aware price instead, it chases from there at the take-profit cadence (10 s) and
  still fills no worse than the natural (Inferred from the documented rules; not observed).
  Every such close is a take-profit to the platform, whatever the exit: it is worked at the
  take-profit cadence, not at the stop-loss one with its fill at the market, and the trade's
  `exit_reason` should read `take_profit` ("take_profit or stop_loss for the resting close that
  filled", /learn/api/strategies; Inferred); the code logs the exit's own reason (`exit`). When
  there is no such price (the position cannot be priced, a credit cost of $0 or less, a debit
  value below $0.05) or the platform refuses the order, the close is
  `ctx.close_trade(trade, reason)` (Code).
- What happens when that limit does not fill (Code). The latch records the request. The code
  does not cancel, replace or re-price it (the platform re-prices it, above), and it never
  stacks a second one: the platform refuses that while the first works (Documented
  (/learn/strategy-code)). Minute by minute: the limit is placed on the
  tick the exit trips (logged `exit`). If the position is still open 60 s later
  (`EXIT_RETRY_S`), or the platform reports the limit unfilled sooner (`on_order_filled`
  with another status, for the position's legs: the escalation then comes on the next
  tick), the code calls `ctx.close_trade(trade, "<reason>_escalated")` (logged
  `exit_escalated`). That call sweeps the resting limit: "the platform sweeps that trade's
  working orders and closes its legs" (Documented (/learn/strategy-code); Assumed until
  2026-12-24, section 6), so a position never has two closing orders. A `ctx.close_trade`
  still open 60 s later is requested again, every 60 s (logged `exit_retry`). The code's close
  is therefore a limit at the bid/ask for at most a minute, then the platform's own close (how
  it prices that close is not stated beyond this: closing orders are laddered,
  "liquidation_order_not_laddered (a closing order could not be re-priced and rests where it
  is)", and a smaller order "starts at the price the legs left start at, as every closing
  order does", /learn/api/strategies); the code does not re-price it. A re-price step replaces
  the order with a new one (`order_repriced`: "both order ids", /learn/api/strategies); whether
  the replaced order reaches `on_order_filled` as a cancel is not stated. If it does, the code
  escalates on the next tick, about 10 s after a limit the platform did not fill at once
  (Inferred).
  The session's last minute (`ESCALATE_BEFORE_CLOSE_S`, from 15:59:00, 12:59:00 on a
  half-day; `ctx.minutes_to_close() <= 1` if `ctx.session_close()` has no `.hour`), as under
  `CLOSE_SHORT_ONLY`: a limit still open at 15:59:00 is escalated then, not 60 s after it was
  placed, and an exit that trips from 15:59:00 on (an `EXIT_TIME` of 15:59, a stop in the
  last minute) gets no limit but `ctx.close_trade(trade, reason)` at once, so no 0DTE
  position is left to settle on an unfilled limit.
- No profit target rests (Code). It is checked on every tick at the natural price, like the
  stops, and closed as above. Any other exit that trips on the same tick wins (under
  `CLOSE_SHORT_ONLY`, except `PREMIUM_STOP`). On a credit structure `PROFIT_TARGET_PCT=100`
  closes only once the cost to close at the natural price is $0, which rarely happens;
  without `CLOSE_SHORT_ONLY` validation gives a heads-up. The generator used to rest the
  target as a `take_profit_order` at the target price, rounded once onto the tick grid (at
  100 %, a $0.05 buy-back). On the live platform that order filled at once at the market
  instead of waiting for its price, so every such trade was a round trip at the spread (a
  condor about -$10 gross, -$19.76 after fees; Observed; section 6, "Resting order fills").
  The pages account for it: a strategy's price "is the trigger, not the price its order ends
  up carrying", and exits are worked "chasing until they close" (/learn/backtesting), so that
  order went in at the platform's starting price, near the market, and was worked to a fill
  (Inferred). The platform's own template decides its target the way the generator now does,
  monitor-then-place (the template measures the cost to close at the mids, the generator at
  the natural price): it places the take-profit only once the cost to close at the mids has reached the target
  (`if ctx.cmp(cost_to_close, target) <= 0:`, /learn/strategy-code).
- Every close order the generator places is marketable when placed, as far as the quotes
  allow: an exit's limit is at or beyond the bids and asks, `ctx.close_trade` hands the close
  to the platform, the `CLOSE_SHORT_ONLY` buy-back is priced at the sum of the asks (a leg
  without an ask at its mid), and the `SELL_ABANDONED_LONG` wing sale waits until the bids
  reach its price (below). Entry orders start at the net mid (Code), and the platform works
  them from there (section 5.4).
  `tests/test_resting_orders.py` checks every resting close against the mids when it is
  placed.
- `CLOSE_SHORT_ONLY` applies to credit structures only (Code, `backend/engine_parts.py`).
  The profit target is monitored here too. An exit first buys back the short
  legs with one marketable limit: `take_profit_order` at the sum of the asks, rounded up to
  the tick grid (a leg without an ask is priced at its mid). That is the position's one
  resting order. If it ends unfilled, it is
  placed again at the then-current ask (logged `exit_retry`): on the next tick when the
  unfilled callback names its legs, otherwise once none of it is working and 60 s have
  passed since it was placed.
- A profit exit (profit target, graduated target, `PREMIUM_STOP`, trailing profit) only buys
  back the shorts. The wings stay open.
- A loss exit (stop loss, graduated stop, short-delta stop, ITM stop, trailing stop, time
  stop, `EXIT_TIME`) also starts with the shorts-only buy-back. It is escalated to
  `ctx.close_trade(trade, "<reason>_escalated")`, which also sells the wings (logged
  `exit_escalated`), in three cases:
  - the shorts are still open 120 s after the exit was first requested (`EXIT_ESCALATE_S`);
  - the shorts are still open 60 s before the session close (15:59:00, or 12:59:00 on a
    half-day), which caps every deadline (`ESCALATE_BEFORE_CLOSE_S`). A loss exit requested
    from that time on is a full close at once;
  - the loss exit trips while a profit buy-back still rests.

  An escalated full close that comes back unfilled is requested again every 60 s.
- With `SELL_ABANDONED_LONG`, wings left over after the shorts are bought back are sold at
  $0.05, a `take_profit_order` placed once their bids add up to $0.05 or more. Until then
  they are held: an offer above the market is never left working (Code). A sell at or below
  the bid fills at once at the bid, so the sale receives the wings' net bid, not $0.05
  (Inferred from /learn/orders); a wing whose own bid is $0 is left out of it and sold by the
  platform's one-tick order (above).
- `on_order_filled(ctx, order)` fires for fills, cancels and rejections, and may fire more
  than once for the same order. The generated handler acts on `order.status == "filled"` and
  is idempotent. When a resting close comes back unfilled, the code places it again as soon
  as the order's legs identify the position, or else once nothing is working (Code).
- `ctx.open_orders()` lists every working order, including other trades' entries and resting
  closes. The reference warns not to gate `on_tick` on it.

### 5.8 State

- `ctx.state` is a dict owned by the strategy. Reading a key that was never set raises.
- The generator seeds every key it uses in `_reset_session`, finding the keys by scanning the
  generated code (Code). `_reset_session` runs from `on_session_start`, and again whenever
  `ctx.session_date()` differs from the stored `day`. The code is therefore correct whether
  or not state persists across sessions, and whether or not `on_session_start` runs.
- `ctx.log(event, **fields)` records material events. `ctx.signal(...)` publishes structured
  events; the generator does not use it.

## 6. Unknown or unverified

| Question | What we know | How the code copes |
|---|---|---|
| Does `ctx.state` persist across sessions? | Treated as **no**: the project owner reports that state does not carry over between sessions (not probed by this project). | Re-seeds on every new session date. Anything that needs earlier sessions (N-day averages, 52-week ranges, warm intraday EMAs) must be bundled into the generated code as dated data, like the event calendar. The harness still tests both `state_mode="session"` and `"persist"`. |
| Is `on_session_start` always called? | Documented as a hook. Not verified that it always runs. | `_ensure_session` on the first tick or fill callback. Harness knob `call_session_start`. |
| Is `on_tick` called outside `PLATFORM_ENTRY_WINDOW`? | The reference implies it runs all session (its exit examples use a one-minute entry window), but does not say so outright. | Strategies that track the session open the window at 09:31 and check the entry time in code. |
| Does a chain read fail before the 0DTE chain has quotes, and does a callback error end the strategy for the session? | Not documented, not probed. Inferred from the live trade counts of the ATM IV strategies (section 7). The documented sentinels are `ctx.option_chain()` "`None` when the tick has no chain" (every builder checks it) and `ctx.expected_move()` "`None` early" (no strategy that traded live calls it). | No chain read in `on_tick` before the entry window or before 09:31. The ATM IV gate checks `ctx.option_chain()` first, and every missing value is no IV, so no entry on that tick; a window that opens at 09:31 rests on that check alone (section 5.5). Harness: `OpeningHarness` (`first_tick`, `unquoted_ticks`, `unquoted` = `raise` / `none` / `no_mid`, `sentinels`, `error_ends_session`) and `IntradayVolChain` in `tests/starlark_harness.py`. |
| Exact tick cadence | Documented as every second, with a warning that ticks per minute vary. | All timing is on the clock. |
| Is the label latch per session? | Inferred from trade counts. The reference says only that the label is the latch. | Before every `ctx.open_trade` the code checks `ctx.trades()` for the label (`_slot_free`, `_count`). |
| Is there a cancel function? | Yes, for resting closes: `ctx.cancel(order)` "Asks for one of your resting closes to be cancelled. Pass the ORDER ... never its id. Returns True when the request was accepted and False when it was not; the final outcome arrives in on_order_filled" (Documented (/learn/strategy-code)); the platform's one-tick sale of a long with a $0 bid cannot be cancelled. `docs/reference/` lists none, and these notes inferred it absent until 2026-12-24. | The code never cancels and never re-prices; the platform re-prices its orders (section 5.7). An exit's limit at the natural price that has not filled is replaced only by `ctx.close_trade` 60 s after the exit (or as soon as it is reported unfilled, and at 15:59:00 at the latest). A stale `CLOSE_SHORT_ONLY` buy-back is replaced only by escalating a loss exit to `ctx.close_trade` (section 5.7). A profit buy-back with no loss exit configured is not replaced by the code; the platform works it like any exit, "relentless" and "uncapped" (section 5.7), so it should not rest to the close as these notes used to say (Inferred). |
| The type of `ctx.session_close()` | Documented (/learn/strategy-code): "Returns the time the session closes, as a time value" (example 2025-06-16T16:00:00-04:00), and `ctx.now()` is "a time value with .hour, .minute and .second fields". `docs/reference/` said only "16:00, or 13:00 on half-days", which left a Time, a string or `None`. | The code reads `.hour` / `.minute` and keeps the fallback to `ctx.minutes_to_close() <= 1` (section 5.3). Harness knob `session_close_type`. |
| Entry fills: price, timing, partial fills | Documented now (sections 5.4 and 5.7): the builder's price is where the entry starts; the platform re-prices it (a tick at each interval, at most 4 retries, `worst` clamping every step) and withdraws it at the window's end; when it fills follows the far-side, inside-the-market and three-second rules; a multi-leg order is atomic. The page warns that "a fill can be smaller than you intended" (/learn/strategy-code). Not stated: the entry cadence's default, and whether the start is the builder's price or the platform's "spread-aware starting price" (/learn/bots). | Reads `t.entry_fill_price` and sizes every close from `trade.legs`. The harness fills at the limit at the end of the tick: it models neither the re-pricing nor the three-second rule (Code). |
| Resting order fills: when they trigger | Documented now (section 5.7). Observed live: a `take_profit_order` the position was not yet worth (the old resting profit target, section 5.7) filled at once at the market price instead of waiting for its price; it was not probed further, by the project owner's choice. The pages account for it: "The price a strategy asks for is the trigger, not the price its order ends up carrying", and exits are re-priced "chasing until they close" (/learn/backtesting), a take-profit a tick every 10 s, "whatever the market does" (/learn/bots); so that order went in at the platform's starting price and was worked to a fill (Inferred). The strategy-code page still calls a take-profit "a limit order that rests at price until it fills"; the observation fits the other pages. A limit at or past the far side "fills at once", at the far side itself (/learn/orders), so a marketable limit at the bid/ask placed as written fills at the net bid/ask, not at a worse market price; whether the platform places a strategy's far-side price as written or replaces it with its spread-aware start is not stated (section 5.7). | Every close order the generator places is marketable when placed, as far as the quotes allow: an exit's close is one limit at the natural price (the asks of the shorts, the bids of the longs) rounded against us, the `CLOSE_SHORT_ONLY` buy-back is priced at the asks (a leg without an ask at its mid), and the `SELL_ABANDONED_LONG` wing sale waits until the bids reach $0.05 (section 5.7). A limit still open 60 s later goes to `ctx.close_trade`. Entry orders start at the net mid (section 5.4). Harness knob `resting_fill` (`next_tick`, `cross`, `never`, `market`; `market` fills a resting order on the next tick at the current cost of its legs at the mids, whatever its price; `next_tick` / `cross` fill a closing limit at its price once the mids reach it; `never` leaves it to the 60 s escalation). `tests/test_resting_orders.py` checks that no generated close rests away from the market (at the mids) and that the strategies whose target used to rest decide the same exits under `market` and `next_tick`. Stops never rely on an order resting before they trip. None of the knobs models the platform's start and chase (section 5.7). |
| `ctx.close_trade`: fill delay, status while pending, can it come back unfilled? | Partly documented: the trade reads `closing` while "that hand-off is still in flight" and `stopped`, "flat, reached by the hand-off", after it (/learn/strategy-code); "A trade can sit in closing for a while" when another trade holds the other side of its contracts (/learn/api/strategies). How the platform prices that close is not stated beyond its closing orders being laddered ("liquidation_order_not_laddered (a closing order could not be re-priced and rests where it is)", /learn/api/strategies); whether it can come back unfilled is not stated. | Requested again after 60 s, with or without `CLOSE_SHORT_ONLY`. Harness knobs `close_delay_ticks`, `closing_status`, `close_failures`. |
| Does `ctx.close_trade` cancel the trade's resting take-profit? | Yes: "the platform sweeps that trade's working orders and closes its legs" (Documented (/learn/strategy-code); the template's comment says the same). Assumed until 2026-12-24; the harness models it. | Both escalations rely on it: without `CLOSE_SHORT_ONLY` for the exit's limit at the natural price, still open 60 s after the exit (section 5.7), with it for a resting buy-back. The cancelled order reaches `on_order_filled` as a non-fill and is not placed again once the exit has been escalated to a full close. |
| `ctx.find_strike_at` | Documented (/learn/strategy-code): `ctx.find_strike_at(option_type, target_strike, exact=False, exclude=[])` "Returns the listed strike nearest to target_strike. With exact=True, only a strike listed exactly at target_strike qualifies, and anything else returns None." `docs/reference/` does not list it. | Not used. |
| Which id does `POST /strategies/preview` return, and does the results endpoint accept `backtest_id`? | The live shape is not recorded in the repository. Live sweeps poll successfully. `models.py` notes that `backtest_id` is a UUID, not the results hash. | Accepts `source_hash`/`hash`, and falls back to `backtest_id`/`id`. A wrong id would get 404s, which count as processing, so the candidate would wait out the 3600 s polling limit. |
| Does resubmitting identical source reuse a stored platform result? | Unknown. | The app's cache serves a stored run instead of a new backtest only when all of these hold: the run completed; it has the same strategy id, signal type, canonical parameters, generated-code fingerprint and data source; it used the current `metrics_version`; and the sweep does not set `overwrite_existing`. The platform's source hash plays no part. `POST /api/sweeps/plan` counts the hits before a sweep starts. |
| Does abandon stop a running backtest? | Not verified. | Best effort only. |
| Account limit on parallel backtests; request-rate limit | Unknown. | Back-pressure (section 3), logged and counted. Default concurrency 1. A sweep's concurrency caps its backtests in flight over all its strategies. |
| Token lifetime | Unknown. | Re-login on a 401. |
| Meaning of `usage_percent` and `rate_limit` in `GET /user` | Unknown. | Not used. `/api/auth/user` passes `usage_percent` through; `rate_limit` is dropped. |
| Does the platform's 128 KB cap count bytes or characters, and is a KB 1,000 or 1,024 bytes? | Not stated: "At most 128 KB of source." (/learn/strategy-code). | The generator's own 24 KiB limit counts UTF-8 bytes (section 5.1), far under 128 KB on any reading. |
| The step budget per callback, and the chain and state Validate runs `build_entry` on | Unknown. Bracketed by the live run: above the costliest canonical strategy that passed, below the refused BREAKEVENS builder (section 5.1). That costliest one, `ccs_iv_rank_breakout`, placed no order on Validate and never traded live (section 2.4), so the bracket's proven lower end is the costliest strategy that traded live: 55,754 (`lib_dadley_flytrap`, under its canonical id; 63,595 for `pcs_30_60_0355` / `_0356` if their live runs as `ira_pcs_30_60_0355` / `_0356` ran today's code, which is not shown). | Builders stay linear in the chain. `tests/test_strategy_step_budget.py` holds every canonical strategy under 200,000 modelled steps. The BREAKEVENS wings and the put x call pair scoring are linear for every method and cap, with no exception: no generated code scores every pair (over the 24 KiB limit, code with the pair window comes in compact form; section 5.1). At SHORT_EM_PCT 100 every wing setup costs at most 107,702 (VIX 80 at 7,819 in trading time, a 312-point move); at SHORT_EM_PCT 300 (the catalog's maximum; VIX 80, the shorts 880 to 940 points out) at most 172,674, where scoring every pair cost up to 2,496,652. Those maxima are for 5-point strikes, 401 per type, without skew: a put skew of 0.02 gives up to 117,694 at SHORT_EM_PCT 100, and 601 strikes per type up to 135,244 at 100 and 207,142 at 300 (section 5.1). What remains grows with the chain's rows and with the candidates per side (about the expected move / strike spacing + 3). Strike spacing: Unknown. The harness models 5-point strikes; these notes record no observation of the spacing of the chain Validate or the backtest serves. On 1-point strikes the modelled cost is higher: with 1,001 strikes per type the canonical builder costs 148,909 at spot 5,000 (VIX 80, 86 points) and 303,055 at 7,349 in trading time (VIX 80, 294 points), against 283,841 / 282,318 for `ccs_iv_rank_breakout` on the same chains; with 1-point strikes within 50 points of spot and 5-point ones beyond, every wing setup costs at most 116,595 at 5,000. |
| Is a window end of 16:00 accepted? | Not tested. | The generator stops at 15:59. |
| When the session range grows, and what `new_sessions_available` means | The window grows by one session per trading day (runs completed on different days end on different sessions). `new_sessions_available` is unknown. | Each completed run stores its window (`window_from`, `window_to`, `window_sessions`). The cache does not look at it: cached runs are not refreshed when the range grows, and re-running needs `overwrite_existing` (section 4). `POST /api/sweeps/plan` and `POST /api/sweeps` warn when cached runs they reuse end before the newest window seen (`stale_cache`, `window_warning`); `GET /api/runs/latest-window` gives that window. |
| Settlement price for held positions | Documented only as "the settlement print". | None needed. |

## 7. Pitfalls we hit and how the code handles them now

| Symptom | Cause | Handling now |
|---|---|---|
| `/api/health` said "unreachable" while the platform answered 200. | `GET /health` returns 200 with an empty body, and the client parsed it as JSON. | `client.health()` treats any 200 as healthy (`tests/test_client_health.py`). |
| Login and every call failed with `CERTIFICATE_VERIFY_FAILED`. | Corporate TLS inspection, while httpx used its bundled certifi CAs. | The OS trust store through `truststore` (section 1). |
| Every run showed the same P&L. | The results came from the offline mock. | Runs and batches carry `data_source`. Mock and live results never share the cache. The UI shows a mock-mode banner. |
| A half-finished backtest was recorded as complete. | Partial snapshots already carry metrics and day rows. | Complete only when `covered_days >= total_sessions` (or, without coverage fields, an idle `exec_status`). The manager checks coverage again. |
| Polling failed right after submission. | The results endpoint answers 404 until the backtest is registered. | A 404 means "still queued". |
| A complete backtest was marked failed. | The `error` field held a blank placeholder such as `{}`. | Blank placeholders are ignored. A real error becomes `failed`, with readable text that includes the line and column. |
| Polls retried for an hour, then failed. | Null or nested metric values failed strict parsing. | The parsed snapshot keeps such values as they are, and the metric mapping skips them. A payload that still cannot be parsed fails at once. |
| `total_pnl` was 0, or a drawdown fraction landed in the dollar column. | The platform reports ending NLV and a fractional `max_drawdown`, not a P&L column. | Explicit key mapping. `total_pnl` is ending NLV minus starting capital. Fractions are converted once. Drawdown comes from the equity series. |
| Trade counts were inflated, then blank. | Day rows are sessions, and `num_filled` counts fills. | Statistics count traded sessions (`stats_basis`). `fills_count` is a separate field. |
| Backtests over 1,046 sessions produced 0 fills. | A `WIDTH` wing of 0.4 points (a premium entered as a width), or a `DELTA` wing inside the short strike, leaves no positive credit. The builder then skipped every tick. | Validation now refuses both, with an explanation: `WIDTH` must be at least 1 point (`MIN_WIDTH_POINTS`), and a `DELTA` wing must be further out of the money than the short strike. Older code silently widened such wings; it no longer does. |
| Percent parameters applied at the wrong scale. | Rescaling based on the value's size (a value below 1 was treated as a fraction). | Each catalog parameter declares its `unit`. `percent_to_fraction` is exactly `v / 100`, applied once (`backend/param_catalog.py`). |
| `parse: ... got if, want indent`, and inverted ORB windows. | Emitter indentation bugs, and windows written with `ctx.between`. | Windows use the minute of day from `ctx.now()`. Times are validated: 09:31-15:59, on a whole minute, and `08:45` is rejected instead of being read as 20:45. `tests/test_strategy_set.py` generates every canonical strategy and sample and runs it in the Starlark harness. |
| Capacity refusals became failed candidates, and those failures were cached. | Parallel previews beyond the account's limit, and a cache that kept failures. | Capacity refusals are back-pressure (section 3), with jitter, a WARNING line each and running counts. Above concurrency 1 the sweep adapts to the account's limit, and refused submissions resubmit first. Only `completed` rows are cache hits. `DEFAULT_CONCURRENCY=1`. |
| Cancelled sweeps left backtests running on the platform. | Nothing told the platform to stop. | Abandon on cancel, timeout, stall and clean shutdown. After a hard kill (a crash, or `uvicorn --reload` on Windows) nothing is abandoned. The new process closes those sweeps within about 120 s (see "Restart-recovery delay" in `backend/optimizers/manager.py`). |
| A backtest stayed at `covered_days: 0` across many polls. | Platform queue latency. | Treated as queued until the 3600 s polling limit. Stall detection starts only once coverage moves. |
| Validate refused `zero_dte_breakeven_ic`: "strategy step budget exceeded: Starlark computation cancelled: too many steps". | The BREAKEVENS search scanned the whole chain for every candidate's wing, and twice more per side for the nearest strikes. | Each side of the chain is read once and sorted; lookups bisect, and every candidate's wing comes from one window that passes each row once. The picks are the same (a differential test against the frozen scan form), for distinct strikes more than 2e-9 apart and DELTA / PREMIUM wing gaps that are, row to row, equal or more than 1e-9 apart (`ctx.cmp`'s tolerance is not transitive; listed quotes meet this). Over the same sessions on a full-size chain, the modelled cost of its costliest callback fell from 737,945 to 41,037 steps. The put x call pair scoring of a two-sided search, which grew with the square of the candidates (up to 2,496,652 at SHORT_EM_PCT 300, VIX 80 at today's level), now scores only the pairs that can still be picked: linear, the same pick (section 5.1). No code scores every pair: code the window pushes over the size limit takes the compact form (the same program without the comments inside its functions) instead of the loop that did. |
| Live iron condors with a profit target (without `CLOSE_SHORT_ONLY`) lost on every trade, about the spread each (-$10 gross, -$19.76 after fees), closing at once after the entry. | The target rested as a `take_profit_order` the position was not yet worth, and the platform filled it at once at the market (section 6, "Resting order fills": the platform works a strategy's exits toward a fill, section 5.7). | The profit target is checked on every tick like the stops, at the natural price (shorts at the ask, longs at the bid), and only then closed, with one limit at that price (`ctx.close_trade` a minute later if it has not filled); no generated close order rests away from the market (section 5.7, `tests/test_resting_orders.py`). |
| Multi-day sources (1 to 30 DTE) could not be expressed. | The platform trades same-day SPX only. | Excluded with a reason (`multi_dte`) in `samples/strategies_import.json`. |
| Strategies with an ATM IV gate (`IV_SOURCE` `ATM_0DTE`) made almost no trades live, over about 1,050 sessions: `ccs_iv_rank_breakout` 0, `whisper_iron_condor_narrow_135pm` 0 and `ccs_vix_iv_dual_filter` 32. Earlier live runs without the IV gate traded the iron condor on 876 sessions and the dual filter on 960. For `ccs_iv_rank_breakout` and `ccs_vix_iv_dual_filter` Validate said "This strategy placed no order on the trading session we checked" (section 2.4). | The gate read the 0DTE chain (`_atm_iv`) in `on_tick` from the session's first tick, before the entry window. These strategies do not follow the session, so nothing checked the clock before the read. Inferred: a chain read before the chain has quotes fails, and the error ends the strategy for the session. The dual filter's `VIX_MAX` gate (25) comes before the read: it traded on 13 of the 24 sessions whose VIX closed above 25 the day before and at or below it that day, and on 19 of the other 1,026 (one-sided Fisher p = 2.6e-15). | The chain is read only inside `ENTRY_TIME_START`..`ENTRY_TIME_END`, never before 09:31, after every other gate and only while a position can still open. `ctx.option_chain()` `None`, a missing strike or quote are no IV, and no IV is no entry on that tick (section 5.5). `tests/test_strategy_iv_entry.py` runs the three strategies under `OpeningHarness`, where chain reads raise for the first ticks and an error ends the session: they trade where the plain harness trades, also when only `ctx.option_chain()` or neither sentinel reports the missing chain, and no canonical strategy reads the chain in `on_tick` before its entry window. Over 1,154 bundled days (2022-05-17 to 2026-12-21, SPX and the VIX linear from the prior close to the close) on `IntradayVolChain` under `OpeningHarness` (five raising ticks from 09:31), the old code entered on 0, 3 and 0 sessions (`ccs_iv_rank_breakout`, `ccs_vix_iv_dual_filter`, `whisper_iron_condor_narrow_135pm`; every other session that reached the read ended) and the new code on 33, 972 and 349, the same as on the harness without the opening model. On every fourth of those days (289) the new code enters on 8, 242 and 86 sessions whether both documented sentinels, only `ctx.option_chain()` or neither report the five raising ticks, and with `ctx.expected_move()` `None` all session; the first version of this fix, which checked `ctx.expected_move()` first, entered on none in that last case. Not yet confirmed live; `ccs_iv_rank_breakout`'s entry tick then costs 116,784 modelled steps, more than any strategy that has traded live (section 5.1). |
