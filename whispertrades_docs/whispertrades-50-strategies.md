# 50 Mechanical Strategies Runnable on WhisperTrades

> **Backtestability summary (added 2026-12-11):** All 50 strategies can be **run live** on WhisperTrades via Schwab, tastytrade, or Tradier. However, only ~41 can be **backtested** on the platform's data engine:
> - ✅ **Backtestable (run + backtest):** strategies on SPXW, SPY, QQQ, IWM, VIX — #1–33, 35, 37–39, 41–42, 49–50.
> - ⚠️ **VIX caveats (#31–33, 35):** VIX option quotes are monthly-only after Dec 2018, so backtests are thin; prefer forward-testing.
> - 🔶 **Live-trade only (no backtest data):** #34, #36 (UVXY/VXX), #40 (XSP — use SPXW as backtest proxy), #43–48 (single-stock structures on AAPL/META/NVDA/TSLA/MSFT).
> - ⚠️ **Structural caveats:** <130 DTE cap on backtestable legs; max 8 concurrent positions per backtest (watch multi-leg ladders like #37); the Wheel (#43) assignment→covered-call conditional is not a native bot rule and needs Variables or two separate bots.

Every strategy below uses **only** WhisperTrades-native bot building blocks: entry filters (VIX, IV, IV Rank, IV Diff, price moves, today/prior-day high-low with time windows, MA crossover, price vs MA, SPX beta weight, Total GEX & GEX wall/flip distances, economic events, starting premium), strike targeting (DTE, delta, %OTM, premium, GEX distance), sizing (fixed qty / leverage / % of portfolio), and exits (profit target %, max profit %, delta stop, stop loss %, %ITM, premium target, trailing stops, timed exit, GEX/MA exits, adjustments, Variables).

**Symbols:** SPXW = SPX PM-settled weeklies (backtestable), SPY, QQQ, IWM, VIX (backtestable); AAPL, MSFT, NVDA, TSLA, META, AMZN, NFLX, GOOG, XSP, UVXY, VXX (live-trade only — no backtest data).

**Sizing defaults:** unless noted, risk 2–5% of portfolio per position (Percent of Portfolio allocation) or 1–2 contracts fixed.

---

## A. Credit spreads & iron condors (premium selling)

| # | Strategy | Instrument | Entry | Strike selection | Exit | Source |
|---|---|---|---|---|---|---|
| 1 | Tastytrade 45-DTE Iron Condor ("Tasty Standard") | SPXW | Weekly, Mon after open | 16Δ short put & call spreads; target DTE 45 | Close at 50% profit; re-enter next cycle | Tastytrade research (4,872 trades, 2005–2023); tradealgo.com IC guide |
| 2 | 45-DTE Iron Condor, 21-DTE management | SPXW | Weekly entry | 16Δ strikes, 45 DTE | Profit target 50% **or** close/manage at 21 DTE | optionstradingiq.com "45 vs 90 DTE IC"; tastylive strangle studies |
| 3 | 0DTE Iron Condor (intraday) | SPXW | Enter 9:45–10:15am ET | 5–10Δ short strikes, 0 DTE | Profit 25–50%; stop 2–3× credit; flat by 3:45pm (timed exit) | Option Omega "Backtest a 0DTE IC on SPX"; 2manyoptions 100ms-data study |
| 4 | 0DTE Breakeven Iron Condor | SPXW | Enter after 10:30am | Strikes placed at expected move (breakevens), 0 DTE | Profit 50%; stop 2× credit; timed exit 3:45pm | Taprofits "9,000-trade 0DTE breakeven IC" study |
| 5 | VIX-gated premium selling | SPY | IV Rank (1yr) ≥ 30 AND VIX ≥ 18 | 20Δ short strike, 7–21 DTE credit spread | Profit 50%; stop 200%; delta stop 55Δ | Tastytrade IV Rank research (tastytrade.com/learn/…/what-is-iv-rank) |
| 6 | Low-VIX avoidance filter on credit spreads | SPY/QQQ | VIX level filter: only enter when VIX 12–25 | 15Δ short strike, 14 DTE | Profit 50%; stop 250% | Tastytrade VIX-band studies; whispertrades entry-filter docs |
| 7 | IV-Diff term-structure spread selling | SPY | IV Diff: front DTE IV > back DTE IV by ≥ 3 pts (backwardation) | Sell 10Δ short put spread, 5–10 DTE | Profit 60%; stop 150%; timed exit 2 DTE | Tastytrade term-structure content; Optionomics vol-skew research |
| 8 | Credit spread on dip (mean-reversion entry) | SPY | "From today's low" ≥ 0.75% move, After 10:00am | 25Δ put credit spread, 10 DTE | Profit 50%; stop 200% | Whispertrades ORB filters; QuantifiedStrategies pullback studies |
| 9 | MA-trend-gated premium selling | SPY | Price vs MA: only sell puts when price > 200-day SMA | 15Δ put credit spread, 30 DTE | Profit 50%; stop 300%; timed exit 7 DTE | Tastytrade SMA-filter content; QuantifiedStrategies 200-day MA backtests |
| 10 | Golden-cross regime put spreads | SPY | 20 SMA crosses above 50 SMA (daily) | 20Δ put credit spread, 21 DTE | Profit 50%; stop 200% | QuantifiedStrategies golden-cross backtests; edgeful MA-crossover guide |
| 11 | Iron butterfly income (short ITM fly) | SPY | Weekly, 7–10 DTE | Short 20Δ body, wings 10 pts | Profit 50%; stop 2× credit | Tastytrade iron butterfly studies |
| 12 | Wide-wing iron condor | SPY | Weekly entry | Wings ≈ 1/10 of underlying price; manage at 21 DTE | Profit 50%; stop 3× credit | Tastylive "Ideal IC wingspan" news-insights article |

## B. Short strangles / straddles (undefined or defined risk)

| # | Strategy | Instrument | Entry | Strike selection | Exit | Source |
|---|---|---|---|---|---|---|
| 13 | Tastytrade 45-DTE 16Δ short strangle | SPXW | Weekly entry | 16Δ short put + 16Δ short call, 45 DTE | Close at 50% profit or 21 DTE; delta stop 1SD | Tastytrade strangle studies; r/tastyworks 16Δ threads |
| 14 | 30Δ aggressive short strangle | SPY | Weekly entry | 30Δ short strikes, 30 DTE | Profit 50%; stop 150%; delta stop 60Δ | r/thetagang 16Δ vs 30Δ return-of-capital comparisons |
| 15 | 0DTE short straddle (intraday) | SPXW | Enter 9:45–10:00am | ATM straddle, 0 DTE | Profit 25% (raises win rate 75%→90%); stop 2× credit; flat 3:45pm | Tastytrade "25% profit target 0DTE" episode |
| 16 | IV-diff contango strangle selling | SPY | IV Diff: today IV ≥ 5 pts above IV N=10 days ago | Sell 15Δ strangle, 7 DTE | Profit 50%; stop 200% | Tastytrade IV Rank/IVx content; optionspilot term-structure blog |
| 17 | Earnings-week strangle avoidance | QQQ/NVDA | Economic events: Avoid mode around OpEx & FOMC; trade only non-event weeks | 20Δ strangle, 14 DTE | Profit 50%; stop 200% | Whispertrades economic-event filter docs; Tastytrade earnings-IV content |
| 18 | Post-earnings IV-crush short strangle | AAPL/MSFT/NFLX | Enter day after earnings (IV collapsed) | 20Δ strangle, 14–21 DTE | Profit 50%; stop 200%; timed exit 7 DTE | Tastylive "Selling Cheap Straddles After Earnings"; ThetaLoop IV-crush math |
| 19 | Defined-risk iron strangle (strangle→condor conversion) | SPY | Weekly | 15Δ short strikes + wings 15 pts | Profit 50%; stop 250% | Tastytrade iron condor/strangle research |
| 20 | GEX-flip regime strangle selling | SPXW | GEX filter: Total GEX > 0 only | 16Δ strangle, 7 DTE | GEX exit on flip cross; profit 50% | SpotGamma GEX research; whispertrades GEX filters |

## C. Long premium / directional debit trades

| # | Strategy | Instrument | Entry | Strike selection | Exit | Source |
|---|---|---|---|---|---|---|
| 21 | MA-crossover long call spread | SPY/QQQ | 20 SMA crosses above 50 SMA (daily) | 30Δ long call, secondary 50Δ, 30 DTE | Profit 100%; stop 50%; timed exit 7 DTE | QuantifiedStrategies MA-crossover backtests |
| 22 | MA-crossover long put spread | SPY/QQQ | 20 SMA crosses below 50 SMA | 30Δ long put, secondary 50Δ, 30 DTE | Profit 100%; stop 50%; timed exit 7 DTE | QuantifiedStrategies MA-crossover backtests |
| 23 | ORB-up call debit spread (0DTE) | SPY | "From today's high" +0.3%, After 9:31am | ATM→50Δ call debit spread, 0 DTE | Profit 50%; stop 50%; flat 3:45pm | options.cafe 0DTE ORB backtest; Candleback SPY ORB study |
| 24 | ORB-down put debit spread (0DTE) | SPY | "From today's low" −0.3%, After 9:31am | ATM→50Δ put debit spread, 0 DTE | Profit 50%; stop 50%; flat 3:45pm | options.cafe 0DTE ORB backtest |
| 25 | 30-min ORB with confirmation | QQQ | Today's high/low move ≥ 0.25% after 10:00am AND price > 20-day SMA | 35Δ debit spread, 5 DTE | Profit 75%; stop 40%; trailing delta | QuantifiedStrategies 30-min ORB backtest |
| 26 | Long straddle before catalyst | SPY/NVDA | Economic events: Trade mode on CPI/FOMC day, enter prior day | ATM straddle, 7–14 DTE | Profit 100%; stop 50%; timed exit 2 DTE before event | ThetaLoop IV-crush research; Tastytrade event-IV content |
| 27 | Long strangle cheap-vol entry | SPY | IV Rank (1yr) ≤ 20 only | 25Δ long strangle, 30 DTE | Profit 100%; stop 50% | Tastytrade IV Rank/percentile guide |
| 28 | Price-vs-MA trend debit spread | SPY | Price > 200-day SMA → call spreads only; below → put spreads only | 40Δ, 21 DTE | Profit 80%; stop 40%; timed exit 5 DTE | QuantifiedStrategies 200-day MA strategy |
| 29 | ORB-fade credit spread (mean reversion) | SPY | "From today's high" +0.5% Before 10:30am → fade | 30Δ call credit spread, 0–2 DTE | Profit 50%; stop 150%; flat 3:45pm | QuantifiedStrategies fade studies; options.cafe |
| 30 | Beta-weighted portfolio hedge gate | SPY + XSP | SPX beta weight filter: open hedge when portfolio beta weight < 0.8 | XSP put debit spread, 14 DTE | Beta-weight exit above 1.2; profit 100% | Whispertrades SPX beta-weight feature docs |

## D. Volatility products (VIX/UVXY/VXX)

| # | Strategy | Instrument | Entry | Strike selection | Exit | Source |
|---|---|---|---|---|---|---|
| 31 | VIX IV-Rank long call spread | VIX | IV Rank (VIX) ≤ 30 | 1–2 strikes OTM call spread, 30 DTE | Profit 100%; stop 50% | Tastytrade "How to trade VIX options based on IV ranks" |
| 32 | VIX IV-Rank long put spread (crash hedge) | VIX | IV Rank ≤ 25 AND price < 200-day SMA | 1–2 strikes OTM put spread, 30 DTE | Profit 150%; stop 50% | Tastytrade VIX IV-rank guide |
| 33 | Backwardation vol spike play | VIX | IV Diff: today IV ≥ 8 pts above 5-day-ago IV | Long VIX call spread, 14 DTE | Profit 100%; stop 50%; timed exit 3 DTE | VolatilityBox long-volatility research; Cboe VIX term-structure docs |
| 34 | Contango mean-reversion short vol | UVXY | IV Diff: front < back (contango) ≥ 5 pts | Short 15Δ put credit spread, 7 DTE | Profit 60%; stop 150% | VolatilityBox VIX contango/backwardation research |
| 35 | VIX spike fade credit spread | VIX | VIX level filter: enter when VIX > 30 | Short 10Δ put credit spread, 7 DTE | Profit 70%; stop 200% | Tastytrade VIX-band studies |
| 36 | UVXY decay harvest | UVXY | Daily entry, VIX 15–25 regime | Short 20Δ call credit spread, 3–7 DTE | Profit 50%; stop 200%; timed exit 1 DTE | Tastytrade UVXY/VXX decay content |

## E. Index premium selling (SPY/QQQ/IWM/XSP)

| # | Strategy | Instrument | Entry | Strike selection | Exit | Source |
|---|---|---|---|---|---|---|
| 37 | Weekly SPY credit spread ladder | SPY | Daily entry window 9:45–11:00am | 10Δ short strike, 5–7 DTE | Profit 50%; stop 250%; timed exit EOD | Tastytrade weekly-premium studies |
| 38 | QQQ momentum-gated puts | QQQ | Price > 20-day SMA → put spreads only | 20Δ put credit spread, 14 DTE | Profit 50%; stop 200% | Tastytrade trend-filter content |
| 39 | IWM small-cap mean reversion | IWM | "From today's low" ≥ 1% move, After 10:30am | 25Δ put credit spread, 7 DTE | Profit 50%; stop 200% | QuantifiedStrategies small-cap reversal studies |
| 40 | XSP alternative (cash-settled) condors | XSP | Weekly | 16Δ short strikes, wings 10 pts | Profit 50%; stop 3× credit | Tastytrade XSP/SPXW comparisons |
| 41 | ORB iron condor (opening-range filtered) | SPY | Today's high/low move ≥ 0.4% Before 10:00am → fade | 15Δ IC, 0 DTE | Profit 40%; stop 2× credit; flat 3:45pm | options.cafe 0DTE ORB backtest |
| 42 | VIX-regime switcher (long vol ↔ short vol) | SPY | IV Rank ≥ 50 → short spreads; IV Rank ≤ 20 → long spreads | 20Δ, 14 DTE | Profit 50%; stop 150% | Tastytrade IV-environment premium-selling research |

## F. Single-stock & hedged structures (live-trade only)

| # | Strategy | Instrument | Entry | Strike selection | Exit | Source |
|---|---|---|---|---|---|---|
| 43 | Wheel strategy (cash-secured puts → covered calls) | NVDA/TSLA/MSFT | Sell 30Δ put, 30–45 DTE; if assigned, sell 30Δ call | 30Δ strikes | Profit 50% on each leg; roll on stop | QuantWheel wheel guide; QuantConnect wheel automation research |
| 44 | Poor man's covered call (PMCC diagonal) | SPY/QQQ | Buy 80Δ 60+ DTE long call; sell 30Δ 30 DTE call monthly | 80Δ/30Δ | Close short leg at 50%; roll before long-leg decay | Tastytrade PMCC concept page; OptionsPro PMCC guide |
| 45 | Calendar spread income (short front, long back) | SPY | IV Diff: front IV > back IV ≥ 3 pts | Long 30 DTE / short 7 DTE ATM | Profit 50% on net debit; stop 30% | Tastytrade calendar spread setup guide |
| 46 | Ratio spread (1×2) with protective put | SPY | Weekly, trend filter: price > 200 SMA | Long 1 ATM call + short 2× 25Δ calls | Profit 50%; stop 100% of credit | Tastytrade ratio spread concept page |
| 47 | Collar on long stock | NVDA/TSLA | Hold stock; sell 20Δ call, buy 20Δ put, 30 DTE | 20Δ strikes | Roll monthly; exit at profit 80% | OptionsPro collar guide |
| 48 | Earnings IV-crush short strangle | AAPL/META | Economic events Avoid mode except earnings week; enter night before | 25Δ strangle, 7 DTE | Profit 50%; stop 2× credit; exit day after event | ThetaLoop IV-crush math; Tastylive post-earnings straddle study |

## G. Macro-event & regime strategies

| # | Strategy | Instrument | Entry | Strike selection | Exit | Source |
|---|---|---|---|---|---|---|
| 49 | FOMC-day avoid + post-FOMC sell | SPY | Economic events: Avoid FOMC day; enter 16Δ spread next morning | 16Δ credit spread, 7 DTE | Profit 50%; stop 250% | Whispertrades economic-event filter docs; Cboe FOMC vol studies |
| 50 | GEX-regime iron fly (SPX) | SPXW | GEX filters: Total GEX > 0 and price > 1% from call wall & put wall | Short strike by GEX distance (0.5% inside walls) | GEX exit on flip cross; profit 50%; stop 2× credit | SpotGamma GEX framework; whispertrades GEX strike targeting |

---

## Notes

- **Backtestability:** SPXW, SPY, QQQ, IWM, VIX strategies can be backtested on WhisperTrades (data from Jan 2016, <130 DTE). Single-stock and VIX/UVXY/VXX strategies are live-trade/forward-test only.
- **Sweep guidance:** WhisperTrades sweeps allow 2 fields at a time. Highest-value 2-field sweeps per strategy family: DTE × delta, stop % × profit target %, IV-rank threshold × VIX band, entry-time × DTE.
- **Sources:** Tastytrade statistics/research (tastylive.com & tastytrade.com), Option Pit / Option Omega 0DTE studies, SpotGamma GEX framework, CBOE index methodologies (PUT, BXM, SPUT, CAL), QuantifiedStrategies MA/ORB backtests, and WhisperTrades platform documentation (docs.whispertrades.com).