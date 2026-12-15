# 10 Mechanical Strategies for WhisperTrades Backtesting

> **Source:** Based on the [`WHIPERTRADES_BOT_CONFIGURATION_GUIDE.md`](WHIPERTRADES_BOT_CONFIGURATION_GUIDE.md) documentation.

This document presents 10 mechanical trading strategies with suggested parameter sweep ranges for backtesting. Each strategy includes recommended minimum, maximum, and step values for key parameters.

---

## Strategy 1: VIX-Filtered Short Put Credit Spread

**Description:** Sell put credit spreads when VIX is in a low range, collecting premium in calm markets.

| Parameter | Min | Max | Step |
|-----------|-----|-----|------|
| VIX Level (min) | 10.0 | 25.0 | 1.0 |
| VIX Level (max) | 15.0 | 30.0 | 1.0 |
| Delta (short put) | 0.10 | 0.30 | 0.05 |
| DTE | 0 | 7 | 1 |
| Profit Target (%) | 10.0 | 50.0 | 5.0 |
| Stop Loss (%) | 50.0 | 200.0 | 10.0 |

---

## Strategy 2: IV Rank Breakout Short Strangle

**Description:** Sell strangles when IV Rank is elevated, expecting mean reversion after a volatility spike.

| Parameter | Min | Max | Step |
|-----------|-----|-----|------|
| IV Rank (min) | 30.0 | 70.0 | 5.0 |
| IV Rank (max) | 40.0 | 90.0 | 5.0 |
| IV (min) | 15.0 | 40.0 | 1.0 |
| IV (max) | 20.0 | 60.0 | 1.0 |
| OTM Strike Distance (%) | 0.5 | 2.0 | 0.25 |
| Profit Target (%) | 20.0 | 80.0 | 5.0 |
| Time Exit (DTE) | 0 | 3 | 1 |

---

## Strategy 3: EMA Crossover Long Straddle

**Description:** Buy straddles when 5-minute EMA crosses above/below a longer EMA, capturing momentum breaks.

| Parameter | Min | Max | Step |
|-----------|-----|-----|------|
| Fast EMA Period | 10 | 30 | 5 |
| Slow EMA Period | 40 | 100 | 5 |
| EMA Crossover Threshold (%) | 0.01 | 0.10 | 0.01 |
| Entry Time Window Start | 9:45 | 11:00 | 15 min |
| Profit Target (%) | 50.0 | 200.0 | 10.0 |
| Stop Loss (%) | 25.0 | 100.0 | 5.0 |

---

## Strategy 3: Opening Range Breakout (ORB) Short Call

**Description:** Enter short calls after price breaks above the high of the first 15 minutes of trading.

| Parameter | Min | Max | Step |
|-----------|-----|-----|------|
| ORB Lookback Minutes | 5 | 30 | 5 |
| From Today's High (%) | 0.01 | 0.20 | 0.01 |
| Latest Entry Time (AM) | 9:45 | 10:30 | 5 min |
| Delta (short call) | 0.10 | 0.40 | 0.05 |
| DTE | 0 | 3 | 1 |
| Profit Target (%) | 10.0 | 50.0 | 5.0 |

---

## Strategy 4: SPX Beta Weight Mean Reversion Put Debit Spread

**Description:** Buy put debit spreads when account SPX Beta Weight is unusually high, betting on reversal.

| Parameter | Min | Max | Step |
|-----------|-----|-----|------|
| SPX Beta Weight (min) | -0.50 | 0.00 | 0.10 |
| SPX Beta Weight (max) | 0.00 | 1.00 | 0.10 |
| Move from Open (%) | 0.5 | 3.0 | 0.25 |
| Debit Paid ($) | 0.10 | 1.50 | 0.10 |
| Profit Target (%) | 20.0 | 80.0 | 5.0 |
| Stop Loss (%) | 25.0 | 100.0 | 5.0 |

---

## Strategy 5: VIX + IV Dual Filter Call Credit Spread

**Description:** Sell call credit spreads only when both VIX and IV are below defined thresholds.

| Parameter | Min | Max | Step |
|-----------|-----|-----|------|
| VIX Level (max) | 12.0 | 25.0 | 1.0 |
| IV (max) | 20.0 | 50.0 | 1.0 |
| Delta (short call) | 0.10 | 0.30 | 0.05 |
| OTM Strike Distance (%) | 0.5 | 2.5 | 0.25 |
| DTE | 0 | 14 | 1 |
| Profit Target (%) | 10.0 | 60.0 | 5.0 |
| Trailing Stop Trail Amount (%) | 10.0 | 50.0 | 5.0 |

---

## Strategy 6: Price vs SMA Pullback Short Put

**Description:** Sell naked puts when price pulls back below a daily SMA, expecting bounce.

| Parameter | Min | Max | Step |
|-----------|-----|-----|------|
| SMA Period (daily) | 10 | 200 | 10 |
| Price vs MA (%) | 0.10 | 2.00 | 0.10 |
| VIX Level (max) | 30.0 | - | - |
| Delta (short put) | 0.20 | 0.50 | 0.05 |
| DTE | 0 | 7 | 1 |
| Profit Target (%) | 10.0 | 50.0 | 5.0 |
| ITM Stop (%) | 1.0 | 5.0 | 0.5 |

---

## Strategy 7: Economic Event Avoidance Iron Condor

**Description:** Sell iron condors avoiding major economic events, capturing theta decay.

| Parameter | Min | Max | Step |
|-----------|-----|-----|------|
| Event Days Before | 0 | 2 | 1 |
| Event Days After | 0 | 2 | 1 |
| Width (call side) | 1.0 | 5.0 | 0.5 |
| Width (put side) | 1.0 | 5.0 | 0.5 |
| DTE | 7 | 30 | 1 |
| Profit Target (%) | 10.0 | 50.0 | 5.0 |
| Max Entries Per Day | 1 | 3 | 1 |

---

## Strategy 8: GEX-Based Short Straddle (SPXW Only)

**Description:** Sell straddles when price is near GEX call wall or flip level, trading dealer gamma exposure.

| Parameter | Min | Max | Step |
|-----------|-----|-----|------|
| From Call Wall (%) | -5.0 | 5.0 | 0.5 |
| From Flip Level (%) | -5.0 | 5.0 | 0.5 |
| From Put Wall (%) | -5.0 | 5.0 | 0.5 |
| Delta (center strike) | 0.05 | 0.20 | 0.05 |
| DTE | 0 | 3 | 1 |
| Profit Target (%) | 10.0 | 40.0 | 2.5 |
| Monitored Stop Sensitivity | Patient | Super Aggressive | - |

---

## Strategy 9: Time-Based Sequential Theta Harvesting

**Description:** Enter sequential credit spreads at specific times, maximizing theta decay with tight risk management.

| Parameter | Min | Max | Step |
|-----------|-----|-----|------|
| Earliest Entry Time | 9:30 | 10:30 | 5 min |
| Latest Entry Time | 12:00 | 15:00 | 15 min |
| Max Entries Per Day | 1 | 5 | 1 |
| Minutes Between Positions | 0 | 120 | 15 |
| Delta (short strike) | 0.15 | 0.35 | 0.05 |
| DTE | 0 | 3 | 1 |
| Profit Target (%) | 10.0 | 30.0 | 2.5 |
| Trailing Stop Trigger Amount (%) | 20.0 | 100.0 | 10.0 |

---

## Recommended Sweep Methodology

```mermaid
graph TD
    A[Define Strategy] --> B[Select Parameter Range]
    B --> C[Run Grid Search]
    C --> D[Record Metrics: P&L, Win Rate, Max Drawdown]
    D --> E[Identify Pareto Optimal Parameters]
    E --> F[Walk-Forward Validation]
    F --> G[Paper Account Testing]
```

### Execution Steps

1. **Define Strategy** — Select one strategy from the list above
2. **Select Parameter Range** — Use the min/max/step values provided
3. **Run Grid Search** — Iterate through all parameter combinations
4. **Record Metrics** — Track P&L, win rate, max drawdown for each combination
5. **Identify Pareto Optimal Parameters** — Find non-dominated solutions
6. **Walk-Forward Validation** — Test on out-of-sample data
7. **Paper Account Testing** — Deploy on simulated account before live trading

---

## Key Metrics to Track During Sweeps

| Metric | Description |
|--------|-------------|
| Net Profit Factor | Gross profits divided by gross losses |
| Win Rate | Percentage of trades that ended in profit |
| Maximum Drawdown | Largest peak-to-trough decline in equity |
| Average Trade Duration | Mean time positions are held |
| Sharpe Ratio | Risk-adjusted return (if multiple trades) |
| Slippage Impact | Test with 0.05, 0.10, 0.25 slippage per contract |

---

## Important Notes from the Guide

- **IV Calculation:** IV is calculated using the Bisection method (consistent across bots and backtests)
- **Monitored Stops:** Require 2-5 consecutive checks depending on sensitivity setting
- **Slippage Warning:** Slippage is likely with stop losses—configure stops below desired levels to account for this
- **Broker-Specific Behaviors:** Different brokers have different trigger semantics (e.g., tastytrade requiring limits for stop orders)

---

> **Disclaimer:** Backtests are not guarantees. Past performance does not guarantee future results. Always consult with a qualified financial advisor before implementing any trading strategy.
