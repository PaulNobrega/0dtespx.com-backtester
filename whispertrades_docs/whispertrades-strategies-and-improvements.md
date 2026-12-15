# WhisperTrades: Platform Research, Mechanical Strategy Survey & Backtest Improvement Plan

> **Backtestability note (added 2026-12-11):** The strategies in this document are all runnable live on WhisperTrades (Schwab, tastytrade, Tradier). Backtesting is limited to SPXW, SPY, QQQ, IWM, and VIX symbols (data from Jan 2016, options <130 DTE, max 8 concurrent positions per backtest). VIX option quotes are monthly-only after Dec 2018 — prefer forward-testing for VIX-based strategies. See the companion file `whispertrades-50-strategies.md` for the full 50-strategy survey with per-category backtestability notes.

> Research compiled from the full docs.whispertrades.com documentation set (92 pages), plus platform behavior notes.
> Purpose: run **fully mechanical, no-code options strategies** on WhisperTrades bots, and know exactly what to backtest and how to sweep parameters.

---

## 1. Platform Overview

WhisperTrades is a **no-code, fully automated options trading platform** with an **intraday options backtester**. It is not a brokerage and not an advisor — it connects to your existing broker account and executes trades according to the strategy configuration you define. Bots monitor option chains and open positions all day, entering and managing/exiting positions strictly per your settings.

**Key facts:**

| Item | Detail |
|---|---|
| Compatible brokers | **Charles Schwab, tastytrade, Tradier** (Public under consideration; E*TRADE, Fidelity, IB, Robinhood, TradeStation, Webull incompatible) |
| Tradeable symbols (bots) | AAPL, AMZN, GOOG, IWM, META, MSFT, NFLX, NVDA, SPCX, SPY, TSLA, UVXY, VIX, VXX, XSP, **SPXW** (SPX daily expirations) |
| Backtestable symbols | **IWM, QQQ, SPXW, SPY, VIX only** — data from **January 2016** |
| Supported strategies | Credit positions (short calls/puts, straddles, strangles, credit spreads, iron butterflies, iron condors) and debit positions (long calls/puts, straddles, strangles, debit spreads, long butterflies/condors) |
| Backtest data quality | Quotes recorded every **10 seconds** with intra-interval sampling and quote smoothing; options under **130 DTE**; liquidity filters exclude extreme deltas/wide spreads |
| Fill model | **Dynamic slippage** (deterministic, derived from real platform fills) or Flat slippage %; benchmarked live vs backtest at **<1% error** on 0DTE high-gamma trades |
| Position limits in backtest | Max **8 positions** per backtest |
| Parameter sweeps | Up to **2 fields per sweep**, start/end/increment; results into one backtest (≤8 positions) or separate backtests + **Heatmap** grid |
| Bot conversion | "Create Bot from this Backtest" copies config (Portfolio Daily Limits are **not** transferred — re-enter manually) |

### Platform limitations that constrain strategy design

1. **No custom code / no indicators beyond the built-in filter set.** You can only use the platform's entry filters (VIX, IV, IV Rank, IV Diff, price moves, MA crossover, GEX, economic events, etc.). No RSI, no custom signals, no multi-leg custom logic beyond the supported position types.
2. **Backtest universe is limited** to IWM, QQQ, SPXW, SPY, VIX. Any strategy tuned on TSLA/NVDA/etc. cannot be backtested — only forward-tested live.
3. **SPXW is PM-settled weeklies only** (no AM monthlies). VIX quotes are monthly-only after Dec 2018.
4. **Stock splits don't trigger early exits in backtests** — positions with a split are held to expiration.
5. **Known data gaps**: SPXW Feb 5 2018 (wide spreads), Mar 13 2020 (wide spreads), May 1 2020 (missing quotes until ~10:30 ET). Expect missed entries/exits on those days.
6. **Sweeps are 2-dimensional.** You cannot sweep 3+ parameters simultaneously; use sequential sweeps or separate-backtest + Heatmap comparisons.
7. **Backtest max 8 positions** when combining sweep results into one backtest.
8. **No shorting stocks, no futures** — options on the listed symbols only.
9. **Bots run 9:31am–3:59pm ET for entries** (no entries in the first minute; monitored/trailing stops check every 10 seconds; profit targets are GTC limit orders at the broker).

---

## 2. Mechanical Strategies Runnable Strictly on WhisperTrades

Each strategy below uses **only** platform-native building blocks: entry filters, strike selection (DTE/delta/premium/%OTM/GEX distance), sizing (fixed qty / leverage / % of portfolio), and exits (profit target %, stop loss %, delta stop, %ITM, trailing, timed exit, GEX/MA exits, adjustments).

### Strategy A — SPX 0DTE/Short-DTE Iron Condor (delta-targeted)
- **Instrument:** SPX (SPXW, PM expirations)
- **Entry:** Every trading day (or Mon–Thu to avoid Friday theta/weekend gap), between 9:45am–11:00am ET (avoid the open chop). Optional filter: VIX between 12–25, or IV Rank < 50.
- **Strike selection:** Target DTE 0–1; short strikes by delta (e.g., 15Δ short put and 15Δ short call); long strikes via secondary spread strike (points or % away) with Smart Spread Width enabled.
- **Exit:** Profit target 50% of credit; stop loss 300% of credit; latest stop time 3:30pm ET; timed exit fallback at 3:45pm.
- **Sizing:** Fixed quantity or % of portfolio (max risk 2–5%).

### Strategy B — SPY/QQQ Credit Spreads with IV-Rank Gating
- **Instrument:** SPY or QQQ
- **Entry:** Daily; only when **IV Rank (1-year) ≥ 30** (sell premium when vol is elevated). Optional: VIX ≥ 18.
- **Strike selection:** Target DTE 7–21; short strike 20–30Δ; spread width via points or Smart Spread Width.
- **Exit:** Profit target 50–75% of credit; stop loss 200–250%; delta stop on short strike (e.g., exit if short strike delta exceeds 55Δ); timed exit at 7 DTE.
- **Sizing:** Leverage amount or % of portfolio.

### Strategy C — Opening Range Breakout (ORB) Debit Spreads
- **Instrument:** SPY or QQQ
- **Entry:** "From today's high" filter — buy when price moves **above today's high by X%** after 9:31am (bullish call debit spread); or "From today's low" for bearish put debit spread. Optional confirmation: price vs MA (above 20-day SMA for longs).
- **Strike selection:** ATM or 30–40Δ long strike; secondary strike 20–40Δ away (debit spread).
- **Exit:** Profit target 50–100% of debit; stop loss 50%; timed exit end of day (0 DTE) or 2–5 DTE.
- **Note:** This is one of the few genuinely *event-driven* mechanical entries the platform supports natively.

### Strategy C2 — ORB Fade (mean-reversion variant)
- **Entry:** "From today's high/low" with **Before** time window (e.g., move from today's low ≥ 0.5% before 10:00am) → fade back toward the open; enter put credit spread or short put when price reverts.
- **Exit:** Profit target 50%; stop loss 150%; timed exit.

### Strategy D — MA Crossover Trend-Following (weekly options)
- **Instrument:** SPY, QQQ, IWM
- **Entry:** Daily SMA crossover filter (e.g., 20 SMA crosses above 50 SMA → long call debit spread; cross below → put debit spread). Check once daily, enter next session.
- **Strike selection:** 30–50Δ, target DTE 21–45.
- **Exit:** Profit target 100%; stop loss 50%; trailing stop (delta trigger 20Δ, trail 10Δ) to let winners run; timed exit at 7 DTE.
- **Alternative:** Price vs MA filter (price above 200-day SMA enables long-only; below disables) as a regime gate on Strategy B.

### Strategy E — GEX-Regime Filtered Premium Selling (SPX only)
- **Instrument:** SPXW
- **Entry:** GEX filters — e.g., only sell iron condors when **Total GEX > 0** (positive gamma regime, expect mean reversion) and price is **> 1% from the call wall and > 1% from the put wall** (room to breathe). Optional: distance-from-flip filter.
- **Strike selection:** Short strikes placed by **distance from GEX level** (e.g., short put 0.5% above put wall, short call 0.5% below call wall) — the platform supports GEX-referenced strike targeting on SPXW.
- **Exit:** GEX exits — close when price crosses the flip level; plus profit target 50% and stop loss 250%.

### Strategy F — IV-Diff / Term-Structure Entries
- **Entry:** IV Diff filter — compare two DTE readings (e.g., 30-day IV vs 7-day IV) or today vs N days ago in IV points. Sell premium when front DTE IV is elevated vs back (backwardation → sell the front); buy premium/debit spreads when front IV is cheap relative to back.
- **Strike selection:** DTE 3–10, delta 20–30.
- **Exit:** Profit target 50%; stop loss 200%; timed exit.

### Strategy G — SPX Beta-Weight Portfolio Gating (hedged multi-position)
- Run Strategy B or A on SPY/QQQ **plus** a hedge position, gated by **SPX Beta Weight** filters:
  - Entry filter: only open when portfolio SPX beta weight is within a band (e.g., 0.8–1.2).
  - Exit: SPX Beta Weight above/below thresholds triggers exits with sensitivity settings.
  - Option Buying Power % stop as a portfolio-level circuit breaker.

### Strategy H — Second-Position Doubling / Position Triggers
- **Enter Second Position:** after a profitable first entry, add a second position same day (pyramid) — gate with Same Day Re-entry on prior trade P/L.
- **Position Trigger:** chain bots — Bot 2 enters only when Bot 1 "Closes at Profit" or "Has No Open Trade" (entry 1 minute after the other exits). Useful for sequential strategy families (e.g., credit spread → then ORB debit).

### Strategy I — Timed-Exit Theta Harvest (baseline for comparison)
- **Entry:** Daily, 10:00am, 5–10Δ short premium (short put/call credit spread on SPY).
- **Exit:** Profit target 25%; **no stop** (or wide 400% stop); timed exit at 3:30pm same day.
- Purpose: baseline "does short-dated premium selling work at all" test; compare against delta-stopped variants.

### Strategy J — Trailing-Stop Trend Capture on Weekly Debit Spreads
- Same entry as D, but exit via **trailing stop**: profit % trigger (e.g., trail once +40%, trail 20%) or delta trailing (trigger 25Δ, trail 15Δ). Tests letting winners run vs fixed targets.

---

## 3. Improvements to Backtest — Sweep Parameters & Ranges

### 3.0 General sweep methodology (platform constraints)

- **Max 2 fields per sweep.** For 3+ parameters, do sequential one-at-a-time sweeps, then confirm the best combination with a 2-field sweep.
- Use **"separate backtests"** mode + **Heatmap** for grids (axes auto-derived from differing configs). Color by risk-adjusted metrics: **MAR, Sharpe, Sortino, Ulcer Index, Profit Factor** — not just Total Return.
- **Read regions, not peaks.** Prefer the center of a good neighborhood (the "Best area" metric) over the single best cell — a lone spike is usually overfit.
- **Test a short date range first** (cost scales with combinations), then re-run winners over 2016→present.
- Always use the **Dynamic fill model** (recommended) with realistic broker fee per contract; set minutes-between-trades to avoid overlapping-entry artifacts.
- Benchmark backtests against live paper trades (platform claims <1% error on 0DTE).
- Remember: **Portfolio Daily Limits don't transfer** from backtest to bot — reconfigure on the bot.

### 3.1 Strategy A — SPX Iron Condor sweeps

| Parameter | Sweep range | Increment | Notes |
|---|---|---|---|
| Target DTE | 0 → 7 | 1 | Core question: is 0DTE better than 1–5DTE after costs? |
| Short strike delta | 5 → 40 | 5 | Sweep alone first; then delta × stop |
| Stop loss % | 100% → 400% | 50% | 100% = 2× credit; find the cliff edge |
| Profit target % | 25% → 80% | 5–10% | Classic tradeoff vs stop width |
| Entry time window (earliest) | 9:31 → 11:00am | 15 min | Later entries = less chop, less premium |
| VIX filter band (min) | 10 → 25 | 5 | Gate entries on vol regime |
| Days-of-week | Mon–Fri vs Mon–Thu | — | Two separate backtests |
| Max entries/day (sequential) | 1 → 3 | 1 | Only if re-entering same day |

**Improvement ideas to test:** delta-stopped exits vs %-stopped exits; timed exit at 3:00 vs 3:45pm; adding a "move from prior close" filter to skip trend days; second-position doubling after a win.

### 3.2 Strategy B — IV-Rank-gated credit spreads

| Parameter | Sweep range | Increment |
|---|---|---|
| IV Rank threshold | 20 → 60 | 5 |
| Target DTE | 7 → 45 | 7 |
| Short strike delta | 10 → 40 | 5 |
| Stop loss % | 150% → 300% | 50% |
| Delta stop (short strike) | 50Δ → 70Δ | 5Δ |
| Profit target % | 40% → 80% | 10% |
| Timed exit DTE | 1 → 14 | 1 |
| IV Diff lookback (N days ago) | 1 → 10 | 1 |

**Improvement ideas:** compare IV-Rank gate vs IV-Diff gate vs no gate (isolates the filter's value); spread width sweep (points: 5/10/20/50) with Smart Spread Width on vs off; VIX-level gate (12–30 bands) as an alternative to IV Rank.

### 3.3 Strategy C — ORB entries

| Parameter | Sweep range | Increment |
|---|---|---|
| Move-from-today's-high threshold | 0.1% → 1.0% | 0.1% |
| "After" time (entry window start) | 9:31 → 11:00am | 15 min |
| "Before" time (entry window end) | 10:00am → 3:00pm | 30 min |
| Long strike delta | 20 → 50 | 5 |
| Secondary strike distance | 10 → 50 pts | 10 pts |
| Stop loss % | 30% → 70% | 10% |
| Profit target % | 30% → 100% | 10% |

**Improvement ideas:** ORB long vs ORB short (fade) — run both; add price-vs-MA confirmation filter; 0DTE vs 2–5DTE for the same ORB signal; same-day timed exit vs next-day exit.

### 3.4 Strategy D — MA crossover

| Parameter | Sweep range | Increment |
|---|---|---|
| Fast SMA | 5 → 30 | 5 |
| Slow SMA | 20 → 200 | 10 |
| Target DTE | 14 → 60 | 7 |
| Long strike delta | 25 → 50 | 5 |
| Trailing trigger (profit %) | 20% → 60% | 10% |
| Trailing trail (profit %) | 10% → 30% | 5% |
| Stop loss % | 30% → 60% | 10% |

**Improvement ideas:** crossover entry vs price-vs-MA regime entry (simpler, fewer whipsaws); add a minimum-move-from-prior-close filter to skip flat signals; weekly vs monthly DTE.

### 3.5 Strategy E — GEX regime (SPX)

| Parameter | Sweep range | Increment |
|---|---|---|
| Distance from call wall | 0.25% → 2% | 0.25% |
| Distance from put wall | 0.25% → 2% | 0.25% |
| Distance from flip | 0.25% → 2% | 0.25% |
| Total GEX threshold | sign-only vs magnitude bands | — |
| GEX exit offset % | 0% → 1% | 0.25% |

**Improvement ideas:** GEX-gated vs GEX-stripped version of the same iron condor (isolates value); GEX as entry filter vs GEX as exit trigger vs both; combine with VIX band.

### 3.6 Cross-cutting improvements (apply to any strategy)

1. **Exit-structure comparison (highest-value sweep):** for every strategy, run a 2-field sweep of **profit target % × stop loss %**, and separately **stop loss % × delta stop**. Look for plateaus, not peaks.
2. **Trailing vs fixed exits:** sweep trailing trigger × trail width; compare against best fixed target/stop from (1).
3. **Time-of-day sensitivity:** sweep earliest entry time (minutes increment) — many intraday edges are really open-chop artifacts.
4. **Leverage sizing:** % of portfolio (max risk) 1% → 10% in 1% steps, judged on **Max Drawdown and Ulcer Index**, not return alone.
5. **Regime robustness:** run the same sweep over sub-periods (2016–2018, 2019–2021, 2022–2023, 2024–present) to check the parameter plateau is stable across volatility regimes.
6. **Fee sensitivity:** re-run top candidates with broker fee per contract at $0.65 vs $0.35 vs $0 (tastytrade zero-fee BTC cutoff) — high-frequency 0DTE strategies are fee-sensitive.
7. **Fill-model sanity:** compare Dynamic vs Flat 0.5%/1% slippage on the winners; if the edge disappears under flat slippage, it's fill-dependent.
8. **Known-bad-date awareness:** exclude or flag Feb 5 2018, Mar 13 2020, May 1 2020 when judging SPXW results.
9. **Symbol constraint:** only IWM/QQQ/SPXW/SPY/VIX are backtestable — if a strategy needs TSLA/NVDA, treat backtests as proxies and forward-test live.
10. **Portfolio daily limits:** configure on the bot manually after "Create Bot from this Backtest"; sweep them in the live bot config, not the backtest.

### 3.2 Suggested backtest roadmap (order of work)

1. **Baseline:** Strategy I (timed-exit theta harvest) on SPY, 2016→present, Dynamic fills — establishes the raw edge of short premium.
2. **Exit optimization:** 2-field sweeps (profit % × stop %) on the baseline; repeat for delta stops.
3. **Filter isolation:** add IV-Rank / VIX / GEX gates one at a time (Strategy B, E) — keep only filters that improve MAR/Sharpe on a *plateau*, not a spike.
4. **Timing:** sweep entry windows on survivors.
5. **Event-driven layer:** ORB (Strategy C) as an uncorrelated addition; check correlation of trade dates with the premium-selling book.
6. **Sizing & limits:** % of portfolio sweep + portfolio daily limits; verify drawdown < tolerance.
7. **Sub-period robustness + fee/fill sensitivity**, then paper-trade the bot and benchmark against the backtest before going live.

---

*End of report. All strategy configurations described are strictly achievable with WhisperTrades' native no-code bot settings — no custom code required.*