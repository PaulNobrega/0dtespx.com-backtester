# WhisperTrades Bot Configuration Guide

> **Disclaimer:** Whispertrades is not a registered brokerage firm or investment/financial advisor. Whispertrades does not manage or hold your money, and we do not make or advise financial decisions on your behalf. We provide a platform to connect to your existing brokerage account, after which you define trading strategies for Whispertrades to execute for you.

## Table of Contents

1. [Overview](#overview)
2. [Supported Brokers and Symbols](#supported-brokers-and-symbols)
3. [Supported Strategies](#supported-strategies)
4. [Bot Configuration Options](#bot-configuration-options)
   - [Run Schedule](#run-schedule)
   - [Allocation Settings](#allocation-settings)
   - [Entry Filters](#entry-filters)
   - [Entry Speed](#entry-speed)
   - [Exit Conditions](#exit-conditions)
   - [Exit Speed](#exit-speed)
   - [Additional Exit Settings](#additional-exit-settings)
   - [Entry Miscellaneous](#entry-miscellaneous)
   - [Bot Variables (Advanced)](#bot-variables-advanced)
   - [Notifications](#notifications)
5. [Compliance Guidance for Backtesting Strategies](#compliance-guidance-for-backtesting-strategies)

---

## 1. Overview

Whispertrades is a configurable and fully-automated trading platform designed for options traders. You configure your own options trading strategies on their website, and their platform will execute those trades for you. You can monitor and control everything via the Whispertrades website, and it requires no software or technical knowledge from you.

### How it Works

1. Create a Whispertrades account
2. Connect your account to one of the supported brokerages using the provided login form
3. Once your broker verifies your login, a connection is established between the broker and Whispertrades
4. Define trading strategies for Whispertrades to execute for you
5. Whispertrades monitors options chains and positions, putting trades on and off based on your criteria

### Key Constraints

- **No API access:** Whispertrades does not provide a public API for external integration
- **Manual configuration:** All bot settings are configured through the Whispertrades web interface
- **Broker integration:** Trades are executed through your connected brokerage account (Schwab, tastytrade, or Tradier)
- **Real-time monitoring:** Bots run every minute during market hours to enter and manage positions

---

## 2. Supported Brokers and Symbols

### Compatible Brokers

| Broker | Status | Notes |
|--------|--------|-------|
| Charles Schwab | Compatible | Full support |
| tastytrade | Compatible | Requires limit for broker stop orders |
| Tradier | Compatible | Full support |
| Paper (Schwab) | Compatible | Simulated trading |

### Under Consideration

- Public

### Incompatible or Not Under Consideration

- E\*TRADE
- Fidelity
- Interactive Brokers
- Robinhood
- TradeStation
- Webull

### Supported Symbols

| Symbol | Description |
|--------|-------------|
| AAPL | Apple Inc. |
| AMZN | Amazon.com Inc. |
| GOOG | Alphabet Inc. |
| IWM | iShares Russell 2000 ETF |
| META | Meta Platforms Inc. |
| MSFT | Microsoft Corporation |
| NFLX | Netflix Inc. |
| NVDA | NVIDIA Corporation |
| QQQ | Invesco QQQ Trust |
| SPCX | S&P Composite Index |
| SPXW | SPX Daily Expirations |
| SPY | SPDR S&P 500 ETF Trust |
| TSLA | Tesla Inc. |
| UVXY | VelocityShares 3x Long VIX |
| VIX | CBOE Volatility Index |
| VXX | iShares 1-3 Month VIX |
| XSP | CME E-mini SPX Options |

---

## 3. Supported Strategies

### Credit Positions

| Strategy | Description |
|----------|-------------|
| Short Calls | Naked call selling |
| Short Puts | Naked put selling |
| Short Straddles | Short call and put at same strike |
| Short Strangles | Short call and put at different strikes |
| Call Credit Spreads | Bear call spread (sell low call, sell high call) |
| Put Credit Spreads | Bull put spread (sell high put, sell low put) |
| Short Iron Butterflies | Short 4-legged butterfly |
| Short Iron Condors | Short 4-legged condor |

### Debit Positions

| Strategy | Description |
|----------|-------------|
| Long Calls | Purchased calls |
| Long Puts | Purchased puts |
| Long Straddles | Long call and put at same strike |
| Long Strangles | Long call and put at different strikes |
| Call Debit Spreads | Bull call spread (buy low call, sell high call) |
| Put Debit Spreads | Bear put spread (buy high put, sell low put) |
| Long Iron Butterflies | Long 4-legged butterfly |
| Long Iron Condors | Long 4-legged condor |

---

## 4. Bot Configuration Options

### Run Schedule

Whispertrades bots run in some capacity between **9:00 AM and 4:30 PM US Eastern Time** on market days. Outside of market hours, bots will run to make adjustments to orders or check for late fills after the market closes.

| Time (ET) | Activity |
|-----------|----------|
| 9:00 AM | Bot adjustments |
| 9:30 AM* | Monitor stops, run adjustments, check profit target fills |
| 9:31 AM - 3:59 PM | Monitor stops, run adjustments, check profit target fills, enter new positions |
| 4:00 PM | Bot adjustments |
| 4:00 PM - 4:15 PM | Check profit target fills after regular session ends |
| 4:20 PM | Mark expired/assigned positions closed |
| 4:30 PM | Bot adjustments |

**Notes:**
- New positions are **not** entered during the first minute (9:30-9:31) of the market session to avoid poor liquidity issues at market open
- All bots run every minute throughout the session to enter new positions or monitor existing positions
- If a bot has an open position with a standing closing order at profit target, the bot will check once a minute to see if the closing order has filled
- Monitored (stop loss, delta, ITM) and trailing stops are checked every 10 seconds

### Allocation Settings

#### Frequency

| Type | Description |
|------|-------------|
| **Sequential** | Enters one position at a time, back to back. Does not search for a new entry until the prior position closes. |
| **Daily** | Enters one position per day based on entry criteria. |
| **Weekly** | Enters one position per week on a specified day of the week. |
| **Monthly** | Enters one position per month on a specific day of the month and time. |

#### Maximum Entries Per Day (Sequential Bots Only)

For Sequential bots, you can optionally restrict the total number of new positions entered during a single day:

| Setting | Range | Purpose |
|---------|-------|---------|
| Max Entries Per Day | 1-5 | Control round-trips per day, limit PDT restrictions, prevent misconfiguration |

#### Maximum Concurrent Positions (Daily, Weekly, Monthly Bots Only)

Daily and Weekly bots can manage more than one position at a time. This setting prevents excessive concurrent exposure:
- Once the bot hits its Maximum Concurrent Positions, it will not enter a new position until an existing one closes

#### Day of Week (Weekly Bots Only)

Weekly bots enter on a specified day. Note:
- A calendar week is Monday through Friday
- If a bot enters on Monday and you later change to Wednesday, the bot will not enter again that week

#### Allocation Type

| Type | Description |
|------|-------------|
| **Leverage Amount** | Specific amount of leverage measured against account Net Liquidation Value (NLV). The bot rounds up or down to the closest number of contracts. |
| **Fixed Contract Quantity** | Provide a specific number of contracts for all new positions. |
| **Percent of Portfolio** | Bot checks account balance (NLV) minus pending deposits and allocates the defined percentage. |

#### Allocation Notes for Debit Positions

> **Warning:** You cannot allocate more than 20% of your account toward debit positions. This is true regardless of allocation type (Leverage, Quantity, or Percent).

If using Leverage or Quantity allocation on a debit position, the bot will use your target leverage or quantity, and if that amount exceeds 20% of your account, the bot will lower the quantity to 20% of your account.

#### Allocation Notes for Credit Positions

You can lose more than 20% notional for a naked position. However, the bots will always assume 20%. If you wish to account for a different loss amount, you can do this by adjusting the allocation percent for your bot. Be aware of available margin in your account.

### Entry Filters

Entry filters determine when a bot is eligible to enter a new position. **All** filters must be met before the bot will attempt to enter.

#### Timing Filters

| Filter | Description |
|--------|-------------|
| **Days of Week** | Choose any combination of days (Monday through Friday) when the bot is eligible to enter |
| **Earliest Entry Time** | Bot will not enter before this time; enters at first run after this time |
| **Latest Entry Time** | Bot will not enter after this time; enters at start of next market session |
| **Same Day Re-entry** | Restricts later entries based on how the last position that day closed (profitable or losing) |

#### Volatility Filters

| Filter | Description |
|--------|-------------|
| **VIX Level** | Current VIX value; bot enters only while inside your range |
| **IV (Implied Volatility)** | Current at-the-money IV of the target option chain, not the IV of actual strikes |
| **IV Rank (IVR)** | Where the underlying's current IV sits within its range over the prior year (0-100) |
| **IV Diff** | Compares two IV or IV Rank readings; can compare two expirations or one expiration with its earlier value |

> **Note:** IV is calculated using Whispertrades' own formula (Bisection method) and uses actual time to expiration rather than whole days. Both Whispertrades bots and backtests use the same IV formula.

#### Price Movement Filters

| Filter | Description |
|--------|-------------|
| **Move from Prior Close** | Underlying's percent move from the prior close |
| **Move from Open** | Percent move measured from today's opening price |
| **From Today's High/Low** | How far the underlying is from the current session's high or low |
| **From Prior Day's High/Low** | Percent measured from the prior session's high or low |

> **Opening Range Breakout (ORB):** Use "From today's high" over 0.05% with "Before 9:45 AM" to enter on a breakout above the high of the first 15 minutes.

#### Technical Indicators

**Simple Moving Averages (SMA) - Daily**

| Property | Details |
|----------|---------|
| Period | Days |
| Example | 200-day SMA = average closing price over last 200 days |
| Current Day | Bot **will include** the current intraday price |
| Price Type | Unadjusted (can lead to false signals following stock splits) |

**Exponential Moving Averages (EMA) - Minute**

| Property | Details |
|----------|---------|
| Period | Minutes |
| Example | 50-minute EMA = average price over last 50 minutes |
| Reset | EMAs reset daily; do not include prices from prior session |
| Completion | EMA is not complete until the number of minutes in the length have occurred |

| Signal Type | Description |
|-------------|-------------|
| **MA Crossover** | Enters while one MA is above/below another by more than the percent set |
| **Price vs MA** | Enters while the underlying price is above/below a MA by more than the percent set |

#### Portfolio and GEX Filters

| Filter | Description |
|--------|-------------|
| **SPX Beta Weight** | Measures how much the account behaves like a holding in SPX; bot enters only when the account's SPX Beta Weight is inside your range |
| **Option Buying Power** | Enters only while the account's free option buying power (as % of value) is between your range |
| **GEX** | Uses GEX values published pre-market; only available to SPXW bots |

**SPX Beta Weight Details:**
- Measures the account **before** the entry (the position about to be entered is not counted)
- Counts bot positions on the account only, including other bots' positions
- If a position cannot be weighted (filled seconds ago, no SPX quote), the bot waits rather than treating as zero
- **Scope options:** Entire book, 0 DTE, Overnight

**GEX Details (SPXW Bots Only):**
- Total GEX: Total dealer gamma exposure across all strikes and expirations
- From Call Wall: How far SPX is from the GEX call wall (positive = above, negative = below)
- From Flip Level: Same for the GEX flip level
- From Put Wall: Same for the GEX put wall

#### Events and Premium Filters

| Filter | Description |
|--------|-------------|
| **Economic Events** | Avoid entering around FOMC, Minutes, CPI, PPI, PCE, NFP, ADP Employment, GDP, ISM PMI, Monthly OpEx, Quad Witching |
| **Starting Premium** | Price of the bot's first order, checked after strike selection |

> **Economic Event Windows:** Days are calendar days around the event day. Both days (before and after) are required; set both to 0 to skip just the event day. This only prevents new positions; existing positions are managed through the event.

### Entry Speed

Entry speed controls how the bot places limit orders when entering new positions. The bot picks a starting price relative to the bid/ask spread, enters a limit order, lets it sit for a few seconds, and if it doesn't fill, adjusts the limit price again.

| Speed | Description | Best For |
|-------|-------------|----------|
| **Super Patient** | Starts near the end of the bid/ask spread; adjusts price very slowly | Low liquidity symbols, wide/stable spreads |
| **Patient** | Starts on the favorable side; slowly adjusts over time | Low liquidity, stable spreads |
| **Normal** | Balance between Patient and Aggressive | Most instruments (recommended default) |
| **Aggressive** | Quick fills without risking a "bad" fill | Highly liquid, rapidly moving markets |
| **Super Aggressive** | Ensures fill above all else; behaves like a market order | Highly liquid, fast-moving markets |

### Exit Conditions

#### Profit Targets

Set a target profit level at which the bot will close the position. You can define profit targets as:
- **Percentage:** Target profit as a percentage of the original entry price
- **Premium Value:** Target profit as a specific premium amount
- **Delta:** Target profit when position delta reaches a certain level

#### Monitored Stops

Monitored stops are evaluated by the bot every 10 seconds while the market is open. They do **not** rest an order at your broker.

| Stop Type | Description |
|-----------|-------------|
| **Stop Loss %** | Closes when position reaches a designated loss percentage |
| **Premium Value Stop** | Closes when position's mid price reaches a designated stop value |
| **Delta Value Stop** | Closes when position reaches a particular delta value |
| **ITM % Stop** | Closes when position is in-the-money by a certain percentage |
| **OTM % Stop** | Closes when position is out-of-the-money by a certain percentage |
| **SPX Beta Weight Stop** | Closes when account's SPX Beta Weight crosses a level |
| **Option Buying Power % Stop** | Closes when free option buying power stays above/below a level |

**Monitored Stop Sensitivity:**

| Sensitivity | Confirmation | Trigger Time |
|-------------|--------------|--------------|
| **Super Patient** | 5 consecutive checks | ~45 seconds (40s-50s) |
| **Patient** | 4 consecutive checks | ~35 seconds (30s-40s) |
| **Normal** | 3 consecutive checks | ~25 seconds (20s-30s) |
| **Aggressive** | 2 consecutive checks | ~15 seconds (10s-20s) |
| **Super Aggressive** | 1 check | ~5 seconds (0s-10s) |

> **Important:** Slippage is likely with stop losses. In rapidly moving markets, configure your stop **below** your desired level (e.g., 80% stop instead of 100%) to account for slippage.

#### Broker Stop Orders

A broker stop order is placed into your brokerage account and rests there as a Good Til Canceled order. Your broker holds, watches, and fires it.

| Feature | Details |
|---------|---------|
| **Coverage** | Works overnight, weekends, and during Whispertrades evaluation gaps |
| **Trigger** | Becomes a market order; not a guaranteed exit price |
| **Limit Field** | Optional on most brokers; required on tastytrade |
| **Resting Order** | Visible in brokerage account and Whispertrades position/order pages |

**Which brokers support broker stop orders:**

| Broker | Supported | Notes |
|--------|-----------|-------|
| Schwab | Yes | Trigger judged against last trade |
| tastytrade | Yes, Limit required | Trigger watched at exchange |
| Tradier | Yes | Trigger basis not configurable |
| Paper | Yes | Simulated |

#### Trailing Stops

Trailing stops monitor position's current profit/loss and watch for a pullback.

| Parameter | Description |
|-----------|-------------|
| **Trail Amount** | Percentage/amount the profit must pull back before confirmation |
| **Trigger Amount** | Optional; only applies trailing stop after reaching this profit level |

**Trail Amount by Position Type:**

| Position | Credit | Debit |
|----------|--------|-------|
| Profit % | Based on entry price; $1.00 pullback from $2.00 entry = 50% trail | Based on entry price; $2.50 trail from $5.00 entry = 50% trail |
| Premium | Trails as premium **increases** | Trails as premium **decreases** |
| Delta | Trails as delta **increases** | Trails as delta **decreases** |

#### Timed Exit

Hold the position all the way to expiration, or define a timed exit at a specific DTE (Days to Expiration).

#### Moving Average Stops

Monitor the underlying price and/or its moving averages and close the position when a moving average signal is met.

| Signal Type | Description |
|-------------|-------------|
| **MA Crossover** | Compares two MAs; if one is above the other, stop is confirmed |
| **MA Value** | Compares underlying price against a MA; if above/below, stop is confirmed |

> Moving average stops are checked every 60 seconds throughout the day.

### Exit Speed

When bots force close a position (manual close or monitored stop), the exit speed controls the order process.

| Speed | Description | Best For |
|-------|-------------|----------|
| **Super Patient** | Starts very favorable; prioritizes fill price over speed | Longer duration / low gamma trades |
| **Patient** | Slightly quicker than Super Patient; prioritizes fill price | Low urgency exits |
| **Normal** | Balance between speed and fill quality | Most situations (recommended default) |
| **Aggressive** | Starts across midpoint; moves quickly | Rapidly moving markets needing quick exit |
| **Super Aggressive** | Starts **outside** the bid/ask spread; ensures exit | Urgent exits where price is secondary |

> **All exit speeds** will attempt fills at over 100% slippage after a certain number of attempts. All are designed to ensure exit; the time to exit is determined by the speed setting.

### Additional Exit Settings

#### Close Short Strike Only

> **Only applicable to Credit Spreads and Short Iron Condors/Butterflies**

If your bot submits a closing order for a spread and you only wish to close the short strike (leaving the long strike on until expiration), enable this option.

#### Sell Abandoned Long Strike

> **Only applicable to Credit Spreads and Short Iron Condors/Butterflies**

If the bot closes the short strike but cannot close the long strike (no bid), enable this to instruct the bot to:
1. Send a Sell to Close order for the abandoned long leg after the position closes
2. Order at minimum price ($0.01 for SPY, $0.05 for SPX)
3. Monitor for a fill for the remainder of the day

> This does not work if the bot is set to "Disable on Close" and moves to Disabled when the primary position closes.

#### Stop Orders with Opposing Legs

For positions with both put and call legs (e.g., Short Iron Condors):
- The **entire** position closes when **either** side meets your stop
- If you want only one side to stop out, run two separate bots (Put Credit Spread + Call Credit Spread)

### Entry Miscellaneous

#### Maximum Entries Per Day (Sequential Bots)

Restrict total new positions per day (1-5) to:
- Control round-trips for PDT restrictions
- Limit the bot to 1 entry per day
- Prevent misconfiguration from causing excessive entries

#### Minutes Between Positions

> **Only applicable if your bot supports more than one entry per day**

Force a cooldown period between positions:
- 0 minutes = immediate re-entry after close
- Specify minutes for a delay/cooldown

#### Move Strike Selection with Conflict

For each leg (long call, short call, long put, short put):

| Setting | Behavior |
|---------|----------|
| **OFF** | Waits for market to move so desired strike does not conflict |
| **ON** | Selects a neighboring strike that does not conflict |

If ON, the bot shifts the specified points up or down from the conflicting strike. Positions with moved strikes are marked with arrows; hover to see the original strike and move direction.

### Bot Variables (Advanced)

Bot variables offer a flexible way to configure advanced automations for individual bots or bots that need to communicate with each other.

#### What is a Bot Variable?

A bot variable consists of:
- **Name:** Meaningful text describing the variable
- **Value:** Either free text or the current state of your bot

#### Variable Values

| Value | Description |
|-------|-------------|
| Bot Current Position Open Count | Number of OPEN positions |
| Bot Positions Entered Today Count | New positions entered today |
| Bot Positions Exited Today Count | Positions exited today |
| Bot Current Position Delta | Current delta (x100 absolute value) |
| Bot Current Position Minutes in Trade | Minutes since entering current position |
| Bot Current Position Days in Trade | Days since entering current position |
| Bot Current Position Minutes to Expiration | Minutes to expiration |
| Bot Current Position DTE | Days to expiration |
| Bot Current Position ITM % | % in-the-money (0 if not ITM) |
| Bot Current Position MID Price | Mid/market price |
| Bot Current Position Profit $ | Current profit in dollars |
| Bot Current Position Profit % | Current profit in percent |
| Last Closed Position Today Profit $ | Profit of last position closed today |
| Bot Profit Realized Today $ | Total profit for all positions closed today |

#### Conditions

Conditions determine when a variable has a value. If conditions are not met, the variable has no value.

| Condition | Description |
|-----------|-------------|
| Day of Week | Specific weekday |
| Earliest/Latest Time of Day | Time window |
| Earliest/Latest Time for Last Closed Position | Time of last close today |
| Min/Max Open Position Count | Number of open positions |
| Min/Max Positions Entered/Exited Today | Daily entry/exit counts |
| Min/Max Current Position Delta | Current delta value |
| Min/Max Current Position Minutes/Days in Trade | Time in current position |
| Min/Max Current Position Minutes/DTE | Time to expiration |
| Min/Max Current Position ITM % | In-the-money percentage |
| Min/Max Current Position MID Price | Market price |
| Min/Max Current Position Profit $/% | Profit levels |
| Min/Max Bot Last Closed Position Today Profit $ | Profit of last close |
| Min/Max Bot Profit Realized Today $ | Total daily profit |

#### Using Variables

**For Entry Conditions:**
- A bot's entry can accept any number of variables
- **All** variables must be true for entry to be valid
- Located in the "Variables (Advanced)" section of entry conditions

**For Exit Conditions:**
- Variables apply only to **monitored stops** (Stop Loss %, Delta, ITM %)
- Variables do **not** apply to profit targets (standing orders)
- For profit targets, add variables to Bot Adjustments

**For Adjustments:**
- If an adjustment has variables, it only executes if all variable conditions are met
- Useful for conditionally removing/adding profit targets or closing early

#### Variable Update Frequency

> Bot variables are **not real-time** (with one exception).

- There can be a 30-60 second delay between condition changes and variable updates
- **Exception:** Variables update immediately when a bot position opens or closes
- Variables clear after market close every day
- Variables tied to a disabled bot clear to no value

### Notifications

Whispertrades provides customizable notifications to track bot activity through multiple delivery channels.

#### Notification Types

| Category | Type | Description |
|----------|------|-------------|
| **Orders** | Order placed | When a new order is placed |
| | Order filled | When a new order is filled |
| | Order canceled | When an adjustment cancels a standing order |
| | Order Fill Review | When an order fills at a price that did not match the market |
| **Positions** | Position % ITM | Sent when a position goes in-the-money |
| | Position % loss | Sent when a position reaches a loss threshold |
| | Position % profit | Sent when a position reaches a profit threshold |
| | Position DTE | Sent when a position reaches a specific DTE |
| | Position delta (loss) | Sent when delta moves against you |
| | Position expired | Sent when a position is held through expiration |
| **Collateral** | Collateral bought | When Whispertrades buys shares during rebalance |
| | Collateral sold | When Whispertrades sells shares during rebalance |
| **Account** | WT low balance | When Whispertrades anticipates running out of funds |

#### Delivery Methods

| Method | Description |
|--------|-------------|
| **Email** | Sent to the email address assigned to your account |
| **SMS** | Text message to your phone ($0.02 per bot text deducted from balance) |
| **Website** | In-app notifications (bell icon with unread counter) |
| **Push** | Push notifications to the Whispertrades iPhone app (free) |
| **Pushover** | Third-party push notification service ($4.99 one-time for lifetime access) |
| **Discord** | Webhook notifications to a Discord channel |

#### Bot Activity Alerts

Under Settings > Notifications > Bot activity, you can choose which bot events also reach you by email, text, push, or Pushover:
- Presets: Email me on errors, Text me on errors, Push me on errors, or Turn everything off
- You can ignore the first N occurrences per hour or day and cap the rest

#### Send Limits

Set maximum notifications per day or per hour to prevent overwhelming alerts. Limits are configured per row.

---

## 5. Compliance Guidance for Backtesting Strategies

### Key Constraints

When backtesting strategies using Whispertrades documentation and tools, observe the following constraints:

1. **No API Access:** There is no public API for automated data retrieval or bot control. All configuration must be done manually through the web interface.

2. **Platform Limitations:**
   - Strategies must be configured through the Whispertrades web UI
   - No programmatic access to bot settings or position management
   - Data must be collected through available export mechanisms (CSV, etc.)

3. **Broker Integration:**
   - All trades execute through connected brokerages (Schwab, tastytrade, Tradier)
   - Backtest results may differ from live execution due to slippage, liquidity, and fill quality
   - Broker-specific behaviors (e.g., tastytrade requiring limits for stop orders) affect strategy performance

### Automation Approach

For backtesting and strategy development:

```
[Strategy Definition] 
    → [Manual Configuration in Whispertrades UI]
    → [Paper Account Testing]
    → [Live Account Deployment]
    → [Performance Monitoring via Dashboard]
```

**Recommended Workflow:**

1. Define strategy parameters (entry/exit criteria, filters, allocation)
2. Configure bot in Whispertrades web interface
3. Test on paper account first
4. Monitor performance through dashboard and notifications
5. Adjust parameters as needed based on real-time data

### Data Points to Capture

When analyzing backtest results or strategy performance, track the following:

| Category | Data Points |
|----------|-------------|
| **Entry** | Date/time, symbol, strike, DTE, IV, premium paid/received, filter status |
| **Exit** | Date/time, exit price, profit/loss, exit reason (target, stop, expiration) |
| **Position** | Max profit, max loss, peak ITM %, average delta, duration |
| **Market** | VIX level, IV rank, SPX beta weight, GEX regime |
| **Execution** | Fill quality, slippage, entry/exit speed setting |

### Important Compliance Notes

- **Backtests are not guarantees:** Past performance does not guarantee future results
- **Slippage matters:** Monitored stops in rapidly moving markets can result in significant slippage
- **IV consistency:** Both bots and backtests use the same IV formula (Bisection method), providing consistent comparison
- **Broker variation:** Different brokers may have different trigger semantics for stop orders
- **Data freshness:** SPX notifications use a derived price from SPY due to exchange restrictions

---

*This guide is for informational purposes only and does not constitute financial advice. Always consult with a qualified financial advisor before implementing any trading strategy.*
