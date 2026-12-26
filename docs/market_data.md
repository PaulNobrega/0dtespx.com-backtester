# Bundled market data (SPX / VIX daily closes, SPX 5-minute EMA seeds)

The 0dtespx platform keeps no daily history, and `ctx.state` does not carry over from one
session to the next. A definition that needs earlier market data therefore gets that data
built into its generated Starlark. This covers a daily SMA, a daily RSI, a VIX rank, and
5-minute EMAs that are already warm at the open. The generator reads it from
`backend/signals/market_data.py`, which loads the files in `backend/signals/data/`.

## Private backtesting only

The bundled files hold **raw index levels**: SPX closes, VIX closes, and EMA values in SPX
points. They are for the user's own private backtests. Bundling is always on: a definition
that needs earlier market data (a daily SMA, a daily RSI, an IV rank, or the EMA crossover)
generates with the data embedded, and no setting turns it on or off.

- Generated code that embeds bundled data starts with this header line
  (`market_data.BUNDLED_DATA_HEADER`):
  `# Bundled market data: SPX (c) S&P Dow Jones Indices, VIX (c) Cboe - private backtesting only.`
  A definition without a bundled filter embeds nothing and has no header.
- An old `.env` that still has the former on/off key for bundling starts normally; the key
  is ignored.
- **Keep the repository private.** The CSV files in `backend/signals/data/` (and the refreshed
  copies in the market data folder, see below) are raw S&P 500 closes and SPX-level EMA
  values: a repository (or fork) that contains them must stay private and must not be pushed
  to a public remote. To share the code, leave `backend/signals/data/` out of the shared copy:
  there the bundled filters are refused ("could not be read") until the files are restored
  (a full rebuild needs a raw download tree, see "Full rebuild").

## How the app manages the bundle

**Shipped and refreshed data.** The files in `backend/signals/data/` are the *shipped*
bundle. The app never writes them (nor any other tracked file). A refresh in the app writes a
*runtime* bundle into the market data folder:

```
MARKET_DATA_DIR=   # .env; empty (the default) = market_data next to DATABASE_PATH
```

```
<MARKET_DATA_DIR>/
  current.json              {"bundle": "<name>"}: the bundle in use (replaced in one step)
  bundles/<name>/           spx_daily.csv, vix_daily.csv, spx_ema_seeds.csv (never changed once
                            published; a directory current.json does not name is never read)
  last_refresh.json         the last refresh outcome (shown after a restart)
```

The app uses the runtime bundle when it loads, passes every loader check (the same checks as
the shipped files), covers at least one session, and is at least as new as the shipped bundle
(its last close and its last EMA seed are not earlier). Otherwise it uses the shipped bundle
and `GET /api/market-data` says why (`source_note`). So a newer shipped bundle (for example
after a `git pull` with appended files) replaces an older refreshed one without any action.

**Refresh in the app.** The Market data panel shows the coverage, whether the shipped or the
refreshed data is in use, how many market days it is behind, and the last refresh; its
**Refresh** button (`POST /api/market-data/refresh`) starts a refresh. One refresh runs at a
time: a second request while one runs starts nothing and returns the running one. A refresh

1. starts from the bundle in use and appends the market days after its last close up to and
   including the latest completed market day (see "Coverage and refresh" for the rules and
   sources). The downloads go to a fresh temporary directory, are only parsed (csv / json /
   LZMA records), and are deleted afterwards;
2. writes the result into a new directory `bundles/<name>` (only `current.json` selects a
   bundle, so it is not read before step 4; it is written in place, not renamed, because on
   Windows a virus scanner that still holds a file just written makes a directory rename
   fail), loads it with every loader check, and checks that the existing rows are unchanged;
3. waits while a sweep is active (queued, running or paused; the panel names the sweeps). A
   sweep therefore never generates candidates from two bundles: every candidate of a sweep
   uses the data that was in use when it started. A paused sweep holds the switch until it is
   resumed and finishes, or is cancelled;
4. switches to the new bundle: `current.json` is replaced in one step (`os.replace`), then the
   loaded bundle and everything derived from it (closes, SMAs, RSIs, VIX ranks, seeds,
   coverage) are replaced in memory, so new runs, validations and code views use the new
   data without a restart. Readers that already hold the old bundle finish on it; no reader
   sees a mix;
5. regenerates the stored Starlark of saved strategies whose code is not what the generator
   now writes for their definition, so the code view and the export match what a run embeds.
   Every saved definition is generated again and compared by the run cache's code fingerprint
   (all of the code but the `# Generated:` line): this catches bundled data from an older range
   (their `_MD_TO` differs) and code from an older generator (an upgrade), and leaves current
   code alone. A strategy saved in the meantime keeps its new code, and the strategy's
   `updated_at` is not changed. A definition that no longer generates keeps its old code and is
   listed in the refresh warnings (the Market data panel shows them; at startup, the server
   log), for example one the longer data pushes over the 24 KB code limit. A BREAKEVENS ic or
   short_strangle pushed over it first takes the compact form (the same program without the
   comments inside its functions, `docs/platform_notes.md` section 5.1); it never changes how
   it picks its strikes. This step also runs after a refresh that added nothing, and at startup.
   Runs always generate the code from the definition, and a run's identity includes the code,
   so a result cached before the refresh is not reused after it. With the startup refresh this
   happens about once per market day: re-running a sweep of such a strategy after a refresh
   runs every candidate again on the platform (the panel says so after a refresh that added
   days).

Older bundle directories are removed after the switch (the previous one is kept). Any failure
before the switch (download, check, a full disk, a locked file) keeps the data in use and is
reported in plain words. A problem after the switch (updating the saved strategies, or the app
shutting down meanwhile) does not undo it: the outcome stays `succeeded` / `partial` and lists
the problem as a warning. A refresh that stops early still applies the days it added
(`partial`, with `stopped_at` and the reason). Revisions of existing rows reported by Cboe
(a changed close, or an old row Cboe no longer lists), and differences against FRED / Yahoo on
the added days, are listed as warnings and never applied.

**At startup.** When the app does not run in mock mode and

```
MARKET_DATA_AUTO_REFRESH=true   # .env (the default); false = only the Refresh button
```

it counts the market days after the last close of the bundle in use, up to and including the
latest completed market day. A market day is complete from 18:00 US Eastern (EST or EDT, by
the US rules), so before 18:00 on a market day the latest completed one is the previous
market day. When more than one market day is missing, one refresh starts in the background.
Startup never waits for it, and it is not retried: a failure is recorded and shown in the
panel. Before that check (also in mock mode and with the setting off), saved strategies with
stale code are regenerated as in step 5. A date past
`economic_calendar.HOLIDAYS_END` cannot be classified: the startup check then starts no
refresh and the panel says the holiday calendar needs extending. The tests
(`tests/conftest.py`) and the browser tests run with `MARKET_DATA_AUTO_REFRESH=false`.

**API.** `GET /api/market-data` returns the coverage, `source` (`shipped` / `runtime`),
`days_behind`, `latest_completed_day`, `auto_refresh`, `last_attempt_at`, `last_success_at`
and `refresh` (`state`: `idle`, `running` with a `stage`, `succeeded`, `partial` or `failed`;
`message`, `appended_days`, `stopped_at`, `stopped_because`, `warnings`, `error`,
`waiting_for_sweep`). `POST /api/market-data/refresh` answers 202 with the same body and
`started` (`false` when a refresh was already running). Both work in mock mode (the refresh
then downloads like in live mode; only the startup refresh is off).

**Offline sources (tests).** `MARKET_DATA_SOURCE_DIR` points the app's refresh at local files
instead of the network (`market_refresh.LocalSource`: `<dir>/<name>.<ext>` for each source,
for example `cboe_spx.csv`, `yahoo_5m.json`; a missing file is a source without data).
`tests/fixtures/market_source.py` writes such a directory with synthetic new market days.

**Command line.** `scripts/refresh_market_data.py` is still available. It uses the same code
(`backend/signals/market_refresh.py`), keeps its flags, and updates the *shipped* files in
`backend/signals/data/` (for a commit), not the market data folder. See "Coverage and refresh".

## Files and sources (one authoritative source per series)

| File | Columns | Rows | Authoritative source | Cross-checks |
|---|---|---|---|---|
| `spx_daily.csv` | `date,close` | 1,752 market days, 2020-01-02 .. 2026-12-21 | Cboe `SPX_History.csv` | FRED SP500 (S&P DJI), Yahoo ^GSPC |
| `vix_daily.csv` | `date,close` | the same 1,752 days | Cboe `VIX_History.csv` (CLOSE) | FRED VIXCLS, Yahoo ^VIX |
| `spx_ema_seeds.csv` | `date,tier,bars,ema10..ema30,ema40..ema100` | 1,156 market days, 2022-05-13 .. 2026-12-21 | derived (see EMA seeds) | real 5-minute bars |
| `validation/duka_basis_halfyear.csv` | per half-year Dukascopy close basis | 10 | derived | |
| `validation/seed_tier_fidelity.json` | full fidelity study output | | derived | |

- **Calendar.** The market days are the weekdays minus the NYSE full-day closures:
  `economic_calendar.MARKET_HOLIDAYS` (2022 on, with the 2025-01-09 closure) and
  `market_data.EARLY_MARKET_HOLIDAYS` (2020-2021). Each must have a weekday Cboe SPX row that
  FRED or Yahoo confirms; Cboe's spurious Sunday 2026-12-06 row is not one. SPX and VIX share
  this calendar. The loader refuses files that miss a market day between their first and
  last row (`MarketDataError`), so a gap can never shift an SMA or VIX window or the seed
  chain silently; the seed file must also have a row for every market day from its first.
- **VIX holiday prints are dropped.** Cboe publishes VIX values on 34 equity holidays from
  2022-05-30 on (Global Trading Hours only). They are not rows and are not in any window.
- **Why Cboe for the SPX close.** Cboe and FRED (the S&P DJI official close) agree on every
  date from 2021-06-01, and on every date in the platform range 2022-06-16 .. 2026-12-18.
  Cboe publishes the newest session a day before FRED, and it is the same publisher as the
  VIX series, so one source covers every row. The bundled values were taken from the files
  retrieved 2026-12-22 (Cboe SPX sha256 `bc74a380...b544`, VIX `22b5c717...d47ad`; FRED and
  Yahoo hashes are in `.audit/market_data/PROVENANCE.md`). Output hashes as built on
  2026-12-22: `spx_daily.csv` `bc5426bb...9d11`, `vix_daily.csv` `9aa6c5a0...9eca`, `spx_ema_seeds.csv` `22debffb...b38d`.
- **Cross-check (differences above 0.01).** No SPX difference falls inside the platform range.
  Inside it only Yahoo's VIX differs (5 dates); Cboe and FRED agree on every VIX date.

| Date | Series | Cboe (bundled) | FRED | Yahoo |
|---|---|---|---|---|
| 2020-03-13 | SPX | 2710.95 | 2711.02 | 2711.02 |
| 2020-05-11 | SPX | 2930.32 | 2930.32 | 2930.19 |
| 2020-10-02 | SPX | 3348.44 | 3348.44 | 3348.42 |
| 2020-10-05 | SPX | 3408.60 | 3408.63 | 3408.60 |
| 2020-10-06 | SPX | 3360.97 | 3360.95 | 3360.97 |
| 2021-08-11 | SPX | 4447.70 | 4447.70 | 4442.41 |
| 2021-08-11, 2021-10-01 | VIX | 16.06, 21.15 | = Cboe | 16.17, 21.10 |
| 2026-02-06 | VIX | 17.76 | = Cboe | 20.37 (truncated bar; CNBC also has 17.76) |
| 2026-11-27 .. 2026-12-02 | VIX | 23.76, 21.85, 19.08, 18.21 | = Cboe | 0.05-0.18 higher (late prints) |

  The three pre-2021 SPX differences from FRED are 0.02-0.07 points. The last SMA200 window
  that contains them ends in 2021, long before the first platform session.

## Licences and terms (not legal advice)

- **S&P 500 index levels.** Copyright S&P Dow Jones Indices LLC. FRED states: "Reproduction
  of S&P 500 in any form is prohibited except with the prior written permission of S&P Dow
  Jones Indices LLC." Bundled SPX closes and SPX-level EMA seeds are for **personal, private
  backtesting only**. Do not publish, share, or redistribute generated code that contains them.
- **VIX.** Copyright Cboe Exchange, Inc. VIX is a registered trademark of Cboe. Citation:
  *Source: Cboe Global Markets, VIX_History.csv
  (https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv)*. FRED republishes
  it as VIXCLS ("Copyrighted: Citation Required"). The cboe.com terms of use apply.
- **Yahoo Finance, CNBC (5-minute and 60-minute bars).** These are undocumented public
  endpoints under personal, non-commercial terms. Their raw bars are **not** bundled. They are
  used only to derive the EMA seeds.
- **Dukascopy (hourly USA500 CFD candles).** No open licence. The raw candles are **not**
  bundled, only the derived seeds.
- All sources are public and key-less. Requests use a generic User-Agent and send no personal
  data.

## Derived series (what the generator reads)

| API | Meaning |
|---|---|
| `coverage()` | `(first, last)` sessions every series covers: today `2022-05-16 .. 2026-12-22`, which includes all 1,051 platform sessions (2022-06-16 .. 2026-12-18). `last` is the market day after the last close. On that day every input is a completed prior close or the seed after the previous day's last bar. |
| `sma_series(n)` | Mean of the **n completed market-day closes before** the session (not platform sessions), compared live with `ctx.spx()`. |
| `rsi_series(n)` | Wilder's RSI(n) of the **completed market-day closes before** the session, warmed up from the first close (see "Daily RSI"). |
| `weekday_values(series, first, last)` | Such a series on every weekday: a holiday gets the next market day's value (no close falls between them). |
| `vix_rank_bounds(window)` | `(low, high)` of the `window` VIX **closes** before the session. The generator uses 252 sessions. The spec's 365-calendar-day window gives different low / high bounds on 51 of the 1,051 platform sessions, but changes the IV-rank decision at the VIX open on at most 5 of them (5 for IVR <= 20; 3 for <= 30 and for 30-90; 2 for 10-90), so there was no strong reason to use it. Closes, not intraday high/low: Cboe's intraday lows carry bad prints (2024-07-19 low 10.62, 2026-11-23 low 15.39), and the intraday variant differs on up to 109 sessions. |
| `ema_seed(fast, slow)` | `(fast, slow, tier)` EMAs at the **start** of the session, i.e. after the previous market day's last 5-minute bar. |

**The platform's previous close is not always the previous market day.** The platform lacks
81 market days in 2022-06-16 .. 2026-12-18. On 62 platform sessions, `ctx.prev_spx_close()` /
`ctx.prev_vix_close()` therefore return an older close than the bundled previous market day.
Every bundled value is keyed to real market days. The daily SMA and the daily RSI use the
real previous market day's close on those sessions too, not the platform's.

## Daily RSI

**Definition** (`DAILY_RSI_PERIOD` 2-50, `DAILY_RSI_LEVEL` 0-100, `DAILY_RSI_MODE` ABOVE / BELOW,
`market_data.rsi_series`):

- The changes are the close-to-close moves of consecutive market days in `spx_daily.csv`.
- The first averages are the simple means of the gains and of the losses of the first N
  changes. Each later change updates them: `avg = (avg * (N - 1) + x) / N`.
- `RSI = 100 - 100 / (1 + avg_gain / avg_loss)`, and 100 while `avg_loss` is 0.
- A session reads the RSI of the closes **up to and including the previous market day**.
  Today's close is not known at entry, so there is no lookahead.
- ABOVE enters while the RSI is **at or above** the level, BELOW while it is **at or below**
  it. The rule is inclusive, like the daily SMA and the IV rank.

**Warm-up.** Wilder's averages start at the first bundled close (2020-01-02). By the first
platform session (2022-06-16), 568 to 616 updates later, the starting averages weigh
((N - 1) / N)^updates in the value:

| Period | Weight of the start at 2022-06-16 | Change if the start were half a year later (2020-07-01), max over platform sessions | Range on the covered sessions |
|---|---|---|---|
| 2 | 4e-186 | 0 | 0.32 .. 99.79 |
| 5 | 4e-60 | 0 | 9.11 .. 94.74 |
| 14 | 4e-20 | 0 | 21.36 .. 82.18 |
| 30 | 2e-9 | 1.4e-7 | 29.72 .. 71.65 |
| 50 | 1e-5 | 1.8e-4 | 35.25 .. 66.88 |

Every platform session therefore reads a converged value: for RSI(50), a decision could only
depend on the starting point when the RSI is within about 2e-5 of the level.
`tests/test_market_data.py` checks every covered session's RSI against an exact (Fraction)
Wilder reference for periods 2, 5, 14, 30 and 50, and the half-year check above.

**What is bundled: the decisions, not the RSI.** Nothing in the filter is live, so each
session's decision is known before the open. The code carries one bit per weekday slot
(`_DRSI`, `encode_bits`), with 1 meaning enter. A holiday slot gets the next market day's
decision.

- **Why not the values.** The other filters carry what their in-session check needs: the SPX
  closes for the SMA (compared with the live SPX), the 252-close low / high for the IV rank
  (with the live VIX), and a blackout bitmap for the event calendar (decided in advance). The
  daily RSI needs only the decision.
- **Exact.** RSI values at 0.1 resolution would decide sessions within 0.05 of the level by
  rounding. The bits are computed from the full-precision RSI: a level a millionth from the
  session's RSI still decides correctly (`tests/test_strategy_daily_rsi.py`).
- **Small.** 1,202 slots take 201 characters, whatever the period, level and mode. That is
  about 1 KB of generated code next to another bundled filter, and 2.8 KB as the only one,
  with the shared decoders. Values would take 2.4 KB (0.1 resolution, 2 characters) or 3.6 KB
  (0.01, 3 characters).
- **Cost.** The level and the mode are written into the decisions. They are code shape
  (`DAILY_RSI_LEVEL` / `DAILY_RSI_MODE` under "Code shape (not read by it): regenerate to
  change", like `DAILY_SMA_DAYS`). A sweep over them generates a new strategy per point, as it
  does for every setting.

**Log.** Each session in the bundled dates logs once
`daily_rsi(day, rule="RSI(14) >= 50", passed=True|False)`. A session outside them logs
`market_data_gap` and follows `OUTSIDE_MARKET_DATA`: SKIP_SESSION enters nothing; TRADE trades
without the daily RSI.

**Validation.**

- `DAILY_RSI_PERIOD` turns the filter on, and needs `DAILY_RSI_MODE` and `DAILY_RSI_LEVEL`.
  `DAILY_RSI_LEVEL` / `DAILY_RSI_MODE` without a period have no effect (warning), as with
  the daily SMA.
- ABOVE 0 and BELOW 100 pass every session. They are reported as having no effect and
  dropped, so nothing is bundled.
- ABOVE 100 and BELOW 0 are refused as never passing. The RSI is 100 only while no close in
  its averages has fallen (0: risen), and Wilder's averages keep every earlier fall or rise.
  No covered session of any period 2-50 reaches 0 or 100.
- Heads-ups (data-dependent, not "no effect"): a level that every bundled session passes
  ("never binds"), or that none passes ("passes no bundled session"). The extreme RSI they
  quote is a true bound (the highest rounded up, the lowest down), to 2 decimals or as many
  more as keep it on its side of the level: a highest RSI of 82.1844 under a level of 82.185
  reads "at most 82.1845", never "at most 82.18".

Combinations: next to the daily SMA(200) and the IV rank, the daily RSI fits, and next to the
EMA crossover and the IV rank too. The EMA crossover with the daily SMA(200) did not fit
before and still does not; the size refusal names "the daily RSI decisions (DAILY_RSI_PERIOD)
about 0.2 KB" among the bundled blocks.

## EMA seeds

**Definition.** An EMA with alpha `2/(N+1)` over RTH 5-minute SPX closes, continued across
sessions, for N in 10..30 and 40..100, step 5 (18 series). Each row holds the values after
that market day's last bar. The in-session code continues from the seed over the session's
own 5-minute closes, starting with the 09:30-09:35 bar.

**One last-bar rule in every tier.** The session's last 5-minute bar (15:55-16:00, or
12:55-13:00 on a half day) closes at the **official close** in `spx_daily.csv`:

- the real-bar tier replaces the vendor's 15:55 bar close;
- the hourly tiers end their last hour's path there.

The real bars' own last close differs from the official close by a median 0.78 pt (p90 2.0),
so a mixed rule alone would move a 10-period seed by about 0.2 bp. In-session, the last bar
is after any entry window.

**Chain.** The chain starts cold at the first bar of 2022-05-02, the first Dukascopy month.
Rows are written from 2022-05-13, the 10th chain day: by then the cold start weighs less than
1e-6 in the slowest EMA. The source for each day is the best complete one:

1. real 5-minute bars (Yahoo ^GSPC 5m, else CNBC .SPX 5M);
2. Yahoo ^GSPC 60-minute bars (OHLC path);
3. Dukascopy USA500IDXUSD hourly BID candles (OHLC path).

The `bars` column records which source was used.

**OHLC path.** Inside each hour the 12 five-minute closes follow a constant-speed path
O->L->H->C when the close sits in the upper half of the range, else O->H->L->C. The hourly
models differ as follows:

- **Yahoo hours** are aligned to 09:30. Yahoo stamps a half day's 12:30-13:00 bar "13:00",
  and it is read as the 12:30 bar. A 16:00 closing-print bar is ignored.
- **Dukascopy candles** are UTC-hour aligned (ET 09:00, 10:00, ...). 09:30-10:00 is a line
  from the SPX open (Yahoo daily open) to the 09:00 candle's close. The candles are used
  **as quoted (no basis shift)**: shifting each day so the last hour hits the official close
  measured clearly worse (78.7% against 85.6% same entry bar).

**Tiers, by session (`ema_seed` keys).**

| Tier | Sessions | Rule |
|---|---|---|
| `exact_5m` | 2026-04-21 .. 2026-12-22 (171) | A 5-minute row is exact once it ends 4 consecutive 5-minute days. The inherited hourly error then weighs (99/101)^312 = 0.002 in the slowest EMA. |
| `yahoo_60m` | 2024-01-26 .. 2026-04-20 (557) | Yahoo 60m rows, plus the 5-minute rows 2026-04-13 and 2026-04-15..17 that are still warming up and so inherit the Yahoo tier (2026-04-14 has no 5-minute bars). |
| `duka_60m` | 2022-05-16 .. 2024-01-25, plus 2026-02-02 and 2026-02-03 (428) | Dukascopy rows. Yahoo's hourly series has gaps on 2026-01-30 and 2026-02-02. |

**A tier label names the bars' source.** Only the exact tier has a warm-up rule (above). The
first session after a change between the two hourly tiers (2024-01-26, and 2026-02-04 after
the two Dukascopy days) is labelled `yahoo_60m` although its seed still carries part of the
Dukascopy chain's difference from the Yahoo chain: about (99/101)^78 = 0.21 of it in EMA100
after one day, about 0.5-0.7 bp, and under 0.05 bp in EMA40; the fast EMAs are clean. That is
below the Yahoo tier's own median slow-seed error (0.9 bp), and the decided tier dates start
the Yahoo tier on 2024-01-26, so the labels follow the source.

**Exact tier warm-up (verified).** Real 5-minute bars exist from 2026-04-13. 2026-04-14 is
missing, and the bars are gap-free from 2026-04-15. The table shows the largest difference
over the 18 periods between the production seeds and two alternative pre-truth chains.

| Row (seed for the next session) | vs a Dukascopy-only pre-chain | vs a cold start at 2026-04-15 (worst case) |
|---|---|---|
| 2026-04-15 | 0.12 bp | 15.9 bp |
| 2026-04-16 | 0.026 bp | 3.3 bp |
| 2026-04-17 | 0.0053 bp | 0.69 bp |
| **2026-04-20 (first exact)** | **0.0011 bp** | 0.15 bp |
| 2026-04-21 | 0.00024 bp | 0.03 bp |

(The Dukascopy-only pre-chain uses the shipped Dukascopy model, as quoted with no basis shift.)

The real pre-chain's error is the Yahoo tier's, about 1-3 bp. After 4 days that leaves at
most about 0.006 bp, so sessions from 2026-04-21 are exact.

### Measured fidelity (decided semantics: fresh crossover, either direction)

**Method.** The truth is the exact_5m seeds for the 170 sessions 2026-04-21 .. 2026-12-21.
Each tier model rebuilds the whole chain without the better sources. Its seed at the start of
each session is compared with the true seed. The session is then replayed over the real
5-minute closes.

- **Entry rule.** Entry is the first flip of a band state machine on
  `gap = (fast - slow) / slow * 100`. The state becomes +1 when gap > threshold and -1 when
  gap < -threshold, and stays unchanged inside the band. Its initial value is the sign at the
  open. In words: a fresh crossover whose separation exceeds the threshold, in either
  direction.
- **Window.** The flip must come on a bar closing in [window start, 15:30].
- **Grid.** All 65 fast/slow pairs, thresholds 0.01-0.10% (step 0.01) and window starts
  09:45-11:00 (step 15 min): 663,000 cases for Yahoo.
- **Dukascopy sample.** Its December 2026 file was not yet published, so it covers 156
  sessions (to 2026-12-01). On the same 156 sessions the Yahoo tier gives the same numbers
  (88.8 / 96.4).
- **Metrics.** "Same bar" counts identical entry bars, including both having no entry.
  "Within 5 min" means at most one bar apart. In brackets are the same rates over the cases
  where the true seeds enter at all (35% of cases).

| Model | Sessions | Seed error fast median / p90 / max (bp) | Slow median / p90 / max (bp) | Same bar / within 5 min, all cases (given a true entry) | Mean shift (min) | Missed / spurious |
|---|---|---|---|---|---|---|
| **yahoo_60m (H_YAHOO_OHLC)**, used | 170 | 1.06 / 3.18 / 13.4 | 0.86 / 2.21 / 10.0 | **88.7 / 96.4** (70.1 / 91.9) | 3.9 | 0.6% / 0.7% |
| **duka_60m (H_DUKA_OHLC, no basis shift)**, used | 156 | 1.98 / 5.64 / 27.6 | 1.21 / 2.95 / 12.6 | **85.6 / 95.1** (62.6 / 89.5) | 5.2 | 0.8% / 1.2% |
| duka_60m with a close basis shift (rejected) | 156 | 3.25 / 8.66 / 44.0 | 2.86 / 6.27 / 32.9 | 78.7 / 90.0 (45.8 / 77.9) | 8.8 | 1.2% / 2.2% |
| FIT_HOURLY ridge stack, 2-fold (rejected, see below) | 170 | 0.82 / 2.70 / 10.6 | 0.57 / 2.19 / 8.6 | 90.0 / 97.1 (73.3 / 93.5) | 3.4 | 0.5% / 0.6% |
| daily-only D_OHLC (baseline) | 170 | 7.03 / 24.20 / 84.2 | 5.92 / 21.57 / 73.5 | 69.2 / 77.8 (25.4 / 49.9) | 20.4 | 4.3% / 4.4% |
| cold start at the previous close (baseline) | 170 | 7.18 / 23.23 / 84.6 | 13.31 / 46.63 / 217.0 | 55.5 / 59.0 (7.7 / 17.7) | 62.5 | 13.2% / 11.8% |

By threshold (same bar / within 5 min, %, averaged over pairs and window starts):

| Tier | 0.01 | 0.02 | 0.03 | 0.04 | 0.05 | 0.06 | 0.07 | 0.08 | 0.09 | 0.10 |
|---|---|---|---|---|---|---|---|---|---|---|
| yahoo_60m | 87.3 / 96.6 | 88.1 / 96.7 | 87.8 / 96.5 | 88.4 / 96.2 | 88.4 / 96.2 | 88.4 / 96.3 | 89.3 / 96.3 | 89.4 / 96.4 | 89.4 / 96.3 | 90.4 / 96.7 |
| duka_60m | 83.7 / 95.2 | 84.7 / 95.3 | 84.7 / 95.1 | 84.9 / 94.7 | 84.9 / 94.8 | 85.4 / 94.7 | 86.4 / 95.2 | 86.6 / 95.2 | 86.7 / 95.1 | 87.6 / 95.5 |

By window start (same bar / within 5 min, %, averaged over pairs and thresholds):

| Tier | 09:45 | 10:00 | 10:15 | 10:30 | 10:45 | 11:00 |
|---|---|---|---|---|---|---|
| yahoo_60m | 84.8 / 95.0 | 87.3 / 95.9 | 88.7 / 96.5 | 89.7 / 96.8 | 90.4 / 97.1 | 91.3 / 97.4 |
| duka_60m | 79.4 / 93.1 | 83.4 / 94.2 | 85.7 / 95.2 | 87.1 / 95.6 | 88.3 / 96.0 | 89.6 / 96.4 |

The weakest single setting is a 0.01% threshold with a 09:45 start: Yahoo 83.5% and
Dukascopy 76.8% same bar.

**Grid averages are not a definition's fidelity.** The figures above average all 65 pairs,
ten thresholds and six window starts, and count a session where neither seed set enters as a
match. A definition with a long window enters on most days, so its own agreement is lower.
For each canonical EMA definition, the same replay with its own settings (a flip on a bar
closing inside its entry window) gives the following (`seed_tier_fidelity.json` ->
`definitions`). The measurement covers 2026-04-21 .. 2026-12-21 only, the sessions with real
5-minute bars; the hourly tiers are applied to the earlier years on that evidence (and the
Dukascopy basis check below).

| Definition (settings) | Tier | Sessions | Same bar / within 5 min, all sessions | Sessions where the exact seeds enter | Same bar / within 5 min there |
|---|---|---|---|---|---|
| mech_ema_crossover_straddle (EMA 20 / 40, 0.05%, 09:45-15:59) | yahoo_60m | 170 | 85.9 / 93.5 | 83 | 77.1 / 92.8 |
| | duka_60m | 156 | 75.6 / 92.9 | 77 | 54.5 / 89.6 |

Of the sessions where the exact seeds enter, the Yahoo seeds miss 1 and the Dukascopy seeds 2;
on the sessions where the exact seeds do not enter, they add 5 and 3 entries.

**Why H_YAHOO_OHLC and not FIT_HOURLY.**

- **What it gains.** FIT_HOURLY is a per-period ridge stack of the Yahoo OHLC-path, Yahoo
  linear-path and daily OHLC seeds. Out of fold it measures +1.3 pt same bar (paired session
  bootstrap 95% CI +0.03 .. +2.5; +1.1 and +1.4 in the two time folds).
- **Why it is not trusted.** Most of the gain comes from a fitted level intercept of
  +0.2 .. +0.6 pt, with weights that sum to 1.0-1.19. These were fitted on the Apr-Dec 2026
  window, a rising market. The model would be applied to 2024-01 .. 2026-04, where no truth
  exists to check it.
- **Maintenance cost.** It also needs two extra chains that a refresh cannot continue.

The plain path model has no fitted parameters.

**Dukascopy basis, 2022-2023 (validation of the hourly basis).** The table compares the
official close with the close of the last RTH hourly candle (15:00-16:00, or 12:00-13:00 on
half days). There is no 5-minute truth before 2026, so this is the evidence that the CFD
tracks the cash index at the cash level in 2022-2023 as it does in 2024-2026.

| Half-year | Sessions | Median (pt) | Mean | p10 | p90 | Median abs | p90 abs | Max abs |
|---|---|---|---|---|---|---|---|---|
| 2022H1 (May-Jun) | 42 | -0.31 | -0.65 | -3.36 | 1.49 | 1.34 | 3.36 | 4.32 |
| 2022H2 | 127 | 0.05 | -0.04 | -1.73 | 1.59 | 0.80 | 2.04 | 4.27 |
| 2023H1 | 124 | -0.04 | -0.02 | -1.11 | 1.18 | 0.52 | 1.65 | 3.93 |
| 2023H2 | 126 | -0.04 | 0.02 | -1.38 | 1.33 | 0.68 | 1.85 | 5.81 |
| 2024H1 | 124 | 0.09 | 0.05 | -2.15 | 2.11 | 1.09 | 2.70 | 9.04 |
| 2024H2 | 128 | -0.08 | -0.13 | -2.56 | 2.68 | 1.43 | 3.31 | 6.03 |
| 2025H1 | 122 | 0.80 | 1.05 | -1.50 | 3.19 | 1.36 | 3.19 | 11.36 |
| 2025H2 | 128 | 0.13 | -0.16 | -2.27 | 2.07 | 1.16 | 2.80 | 5.36 |
| 2026H1 | 123 | 0.09 | 0.19 | -2.90 | 2.83 | 1.34 | 3.88 | 28.18 |
| 2026H2 | 106 | -0.39 | -0.54 | -3.51 | 1.63 | 1.28 | 3.68 | 13.90 |

- **2022-2023 against later years.** The 2022-2023 medians are within +-0.31 pt and the p90
  absolute gaps are 1.6-3.4 pt, no worse than 2024-2026, where the tier was measured. No
  basis shift is applied.
- **Stability check.** The shipped Dukascopy seeds (no basis shift) and the Yahoo seeds were
  also compared per half-year from 2024 on, as the largest difference over N = 10/40/100. The
  median is 2.3-3.6 bp (p90 5.1-10.8 bp) in every half-year, so the hourly-candle model is
  stable over time (`seed_tier_fidelity.json`).

**What is not measured.**

- **Platform bars.** How the platform builds its own 5-minute bars from `ctx.spx()` ticks is
  unknown. The exact tier is exact against Yahoo/CNBC bars, which agree with each other on
  3,474 overlapping bars: median difference 0.0001, 8 bars above 0.01, max 4.26. A short live
  comparison is still recommended.
- **Bad high/low prints.** Yahoo 5-minute high/low values contain bad prints, for example on
  2026-11-09 and 2026-11-24. Only closes are used.

## Encoding in generated code

All streams are indexed by **weekday slot**: `k = _day_number(iso) - _MD_BASE` (a Monday,
2019-12-30), `slot = k // 7 * 5 + k % 7`. `_day_number` is byte-identical to the
event-calendar bitmap's helper, so a program that has both emits it once.

| Encoding | Used for | Capacity (generation fails clearly beyond it) | Size |
|---|---|---|---|
| Fixed 3-char base-91 per weekday slot: stored `round(v*100) - 200000`; `~~~` = holiday / no value | SPX closes, EMA seeds | 2000.00 .. 9535.69 (`fixed_capacity(3, 200000)`); `width=4` widens it | SMA10 3.6 KB, SMA200 4.2 KB of closes; one fast/slow seed pair 7.1 KB |
| Run-length: 3-char value (cents) + 2-char length in weekday slots; holidays continue the run; runs over 8,280 slots are split | VIX rank low / high (the generator emits `value_width=3`) | 0.00 .. 7535.70 (`run_capacity(3, 0)`; the API default `value_width=2` caps at 82.80) | 43 + 30 runs x 5 chars = 365 B |
| Run-length: 1-char value + 2-char length | seed tier (`TIER_CODES`) | 0 .. 90 | 5 runs = 15 B |
| Bits: 6 per character (alphabet index 0..63), `_N` slots; every weekday needs a decision | daily RSI decisions | 0 / 1 | 1,202 slots = 201 B |

- **Alphabet.** 0x23..0x7E without the backslash, so encoded text needs no escaping inside a
  Starlark string.
- **Overflow.** A value that does not fit raises `MarketDataEncodingError`, which names the
  date, the value and the capacity. So does a market day without a value inside the range.
- **Headroom today.** SPX ranges 2237.40 .. 7818.93 (cap 2000.00 .. 9535.69). The highest
  VIX close is 82.69 on 2020-03-16; the generator's 3-character VIX runs hold up to 7535.70, so
  no VIX level can overflow them (2-character runs would cap at 82.80).
- **Decoders.** `STARLARK_DAY_NUMBER`, `STARLARK_BASE`, `STARLARK_B91`, `STARLARK_SLOT`,
  `STARLARK_FIXED`, `STARLARK_PRIOR_SUM`, `STARLARK_RUN`, `STARLARK_BIT` and
  `STARLARK_TIER_NAMES` total about 2.1 KB. `tests/test_market_data.py` runs them in
  starlark-pyo3 on every date in coverage, and every value is exact. `STARLARK_BIT` uses no
  bitwise operators (`//` and `%`, as the event bitmap).

## Coverage and refresh

Sessions after `coverage()[1]` follow the definition's `OUTSIDE_MARKET_DATA`:

- `SKIP_SESSION` (the default) skips the session;
- `TRADE` trades without the bundled filters.

Either way the session logs `market_data_gap` once. Validation shows a heads-up only when the
coverage end is more than 7 days before today (`param_catalog.MARKET_DATA_STALE_DAYS`); it
points to the Refresh button of the Market data panel. A definition embeds the data in use
when its code is generated, so the code of a run, a sweep candidate or a code view always
matches one bundle.

**Refresh** (append only). In the app: the Market data panel's Refresh, or the startup
refresh (see "How the app manages the bundle"). From the command line (run from the project
root; this updates the shipped files in `backend/signals/data/`):

```
C:/Programming/tester/.venv/Scripts/python -I scripts/refresh_market_data.py --dry-run   # download, cross-check, report
C:/Programming/tester/.venv/Scripts/python -I scripts/refresh_market_data.py             # ... and append
C:/Programming/tester/.venv/Scripts/python -m pytest tests/test_market_data.py -q
```

The tests compare the bundle with the research downloads only up to their last day
(2026-12-21), so they stay green after an append; the loader's calendar check fails them if
an append ever left a gap.

**What it downloads.** Every download goes to its own new directory inside a temporary
directory (the command line's `--raw-dir DIR` keeps them in a new, empty directory instead).
The files are only parsed (csv / json / LZMA records), never executed, and the script runs
under `python -I`.
TLS goes through the OS trust store (a `truststore.SSLContext` for the refresh's own HTTP
client; TLS elsewhere in the app is not changed) with a generic User-Agent. It fetches:

- Cboe SPX / VIX history;
- FRED SP500 / VIXCLS (cross-check);
- Yahoo ^GSPC / ^VIX daily (calendar confirmation and cross-check);
- Yahoo ^GSPC 5m (last 60 days) and 60m (last 730 days);
- CNBC .SPX 5M for each new session;
- the Dukascopy hourly file only for a month whose sessions lack both.

**What it appends.** The holiday lists (not the sources) say which days are market days.
It takes the market days after the last row up to and including the latest completed market
day (from 18:00 US Eastern on a market day, that day; before, the previous market day) in
order, while each meets all of these:

- it has a Cboe SPX close that FRED or Yahoo confirms;
- it has a Cboe VIX close;
- it has a complete intraday session.

The first market day that fails stops the extension there (`stopped_at`, with the reason in
`stopped_because`); no later day is appended past it, even when the later days are complete.
A confirmed close on a day the holiday lists call closed, or a range past
`economic_calendar.HOLIDAYS_END`, is an error (extend the holiday list first). Cboe revisions
of existing rows, and differences above 0.01 against FRED / Yahoo, are reported and never
applied silently.
New seeds continue the chain from the last row (4-decimal values) in the best tier available.

**How often.** Refresh **at least every 8 weeks** to keep new sessions in the exact tier.
Yahoo 5m reaches back 60 days, and CNBC 5M (from 2026-04-13) is the fallback. When both are
missing, sessions get the Yahoo 60m tier (the refresh fetches 730 days of 60-minute bars).
A session with neither falls back to the Dukascopy hourly file of its month; if that month is
not published yet, the extension stops at that session. The exact tier resumes after 4
five-minute days.

**Full rebuild** (offline, from the research downloads; reproduces the files byte for byte,
which the tests check):

```
C:/Programming/tester/.venv/Scripts/python -I scripts/refresh_market_data.py \
    --rebuild-from C:/Programming/tester/.audit/market_data/raw --cutoff 2026-12-21
```

A rebuild from a newer download tree can move tier boundaries, because Yahoo's 60m window
slides. Prefer appending.
