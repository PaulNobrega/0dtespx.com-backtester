provide all examples of working code snippets that demonstrate how to code in this language for 0dtespx. i need comprehensive examples for each possible use

Thought for 1m 20s
Below are working reference patterns for the strategy language, organized by use. All of them are complete functions in the same dialect — no imports, no classes, no f-strings, no try/except, == None / != None for nulls. Every strategy you write is one of these blocks plus the required entry-window declaration.

0. The mandatory skeleton
Every source declares its entry window at module level and never re-implements it in code. The platform will not open a trade before the start, at or after the end, or on an excluded weekday.

PLATFORM_ENTRY_WINDOW = {"start": "09:31", "end": "09:32"}          # enter at 09:31 ET, every trading day
# PLATFORM_ENTRY_WINDOW = {"start": "09:45", "end": "09:46"}        # exactly 09:45
# PLATFORM_ENTRY_WINDOW = {"start": "09:35", "end": "10:01"}        # any time 09:35-10:00
# PLATFORM_ENTRY_WINDOW = {"start": "09:31", "end": "09:32", "days": [0, 1, 2, 3]}   # every day except Friday

def on_session_start(ctx):
    ctx.state["closing"] = {}       # label -> a resting close is working for that trade
    ctx.state["rearm"] = False      # a close came back unfilled; re-check the book next tick

def on_tick(ctx):
    pass

def on_order_filled(ctx, order):
    pass

def on_session_end(ctx):
    pass
Weekday numbers are Monday=0 … Sunday=6 — the same numbers ctx.now().weekday() returns.

1. Minimal complete strategy: one trade at the open, hold to settlement
No exit code at all is required — SPX is cash settled, so a held position resolves at the settlement print.

PLATFORM_ENTRY_WINDOW = {"start": "09:31", "end": "09:32"}

def build_condor(ctx):
    short_call_s = ctx.find_strike_by_delta("call", 0.16)
    short_put_s = ctx.find_strike_by_delta("put", 0.16)
    if short_call_s == None or short_put_s == None:
        return None
    short_call = ctx.option(short_call_s, "call")
    long_call = ctx.option(short_call_s + 50, "call")
    short_put = ctx.option(short_put_s, "put")
    long_put = ctx.option(short_put_s - 50, "put")
    if short_call == None or long_call == None or short_put == None or long_put == None:
        return None
    entry_legs = [
        ctx.leg(short_call, "sell", 1),
        ctx.leg(long_call, "buy", 1),
        ctx.leg(short_put, "sell", 1),
        ctx.leg(long_put, "buy", 1),
    ]
    credit = (short_call.mid - long_call.mid) + (short_put.mid - long_put.mid)
    if ctx.cmp(credit, 0.0) <= 0:
        return None
    return [entry_legs, ctx.snap_to_tick(credit), "credit"]

def on_tick(ctx):
    ctx.open_trade("condor", build_condor)      # the label is the latch; safe to call every tick
2. Builder return shapes
A builder is pure construction from the current market. It never places, cancels, logs, or touches ctx.state (reading it is banned too).

def build_example(ctx):
    # (a) skip this tick — the platform just asks again later
    short_s = ctx.find_strike_by_delta("put", 0.20)
    if short_s == None:
        return None

    # ... legs + price ...
    entry_legs = [...]                       # its own uniquely-named variable, assigned once
    price = 1.25

    # (b) legs, limit price, effect
    return [entry_legs, ctx.snap_to_tick(price), "credit"]

    # (c) legs, limit price, effect, worst acceptable price
    # return [entry_legs, ctx.snap_to_tick(price), "credit", ctx.snap_to_tick(0.95)]
Premium sign is structural for credit and debit structures — a non-positive net means bad chain data right now, so skip; never flip the effect.

    if ctx.cmp(credit, 0.0) <= 0:
        return None                                   # credit structure
    # if ctx.cmp(debit, 0.0) <= 0: return None        # debit structure — same rule, other side
Only a structure whose net premium is genuinely either sign uses the single conditional return. A risk reversal is the classic case (it's defined-risk here because the short put carries a long put wing):

def build_risk_reversal(ctx):
    long_call_s = ctx.find_strike_by_delta("call", 0.20)
    short_put_s = ctx.find_strike_by_delta("put", 0.20)
    if long_call_s == None or short_put_s == None:
        return None
    long_call = ctx.option(long_call_s, "call")
    short_put = ctx.option(short_put_s, "put")
    wing_put = ctx.option(short_put_s - 50, "put")
    if long_call == None or short_put == None or wing_put == None:
        return None
    entry_legs = [
        ctx.leg(long_call, "buy", 1),
        ctx.leg(short_put, "sell", 1),
        ctx.leg(wing_put, "buy", 1),
    ]
    net = short_put.mid - long_call.mid - wing_put.mid          # positive = credit received
    return [entry_legs, ctx.snap_to_tick(net if net >= 0.0 else -net), "credit" if net >= 0.0 else "debit"]
3. Strike selection — every helper
def build_put_credit_spread(ctx):
    # delta
    short_s = ctx.find_strike_by_delta("put", 0.16)
    # fixed points OTM from spot
    if short_s == None:
        short_s = ctx.find_strike_by_offset("put", 40)
    if short_s == None:
        return None

    # wing a fixed width from the SHORT STRIKE (not from spot) — keeps the width constant
    long_s = short_s - 25

    short_put = ctx.option(short_s, "put")
    long_put = ctx.option(long_s, "put")
    if short_put == None or long_put == None:
        return None

    entry_legs = [ctx.leg(short_put, "sell", 1), ctx.leg(long_put, "buy", 1)]
    credit = short_put.mid - long_put.mid
    if ctx.cmp(credit, 0.0) <= 0:
        return None
    return [entry_legs, ctx.snap_to_tick(credit), "credit"]
Notes on the helpers: find_strike_by_delta takes an absolute delta (0.16 matches +0.16 calls and -0.16 puts) and returns an int strike or None. find_strike_by_offset(type, points) measures from current SPX — negative points is ITM (find_strike_by_offset("put", -25) is a put strike above spot). ctx.atm_strike() gives the nearest listed strike. ctx.option_chain() returns None when a tick has no chain data — guard it before iterating.

Scanning the chain for a target credit (walk the chain, pick the strike whose mid is nearest the target per-share price):

def build_put_spread_near_credit(ctx):
    chain = ctx.option_chain()
    if chain == None:
        return None
    best = None
    best_diff = 0.0
    for o in chain:
        if o.option_type != "put":
            continue
        if ctx.cmp(o.delta, 0.0) == 0:
            continue
        d = o.mid - 1.00                    # target $1.00 of credit per share
        if d < 0.0:
            d = -d
        if best == None or ctx.cmp(d, best_diff) < 0:
            best = o
            best_diff = d
    if best == None:
        return None
    long_put = ctx.option(best.strike - 25, "put")
    if long_put == None:
        return None
    entry_legs = [ctx.leg(best, "sell", 1), ctx.leg(long_put, "buy", 1)]
    credit = best.mid - long_put.mid
    if ctx.cmp(credit, 0.0) <= 0:
        return None
    return [entry_legs, ctx.snap_to_tick(credit), "credit"]
4. Other structures
Call credit spread (bearish-to-neutral):

def build_call_credit_spread(ctx):
    short_s = ctx.find_strike_by_delta("call", 0.16)
    if short_s == None:
        return None
    short_call = ctx.option(short_s, "call")
    long_call = ctx.option(short_s + 25, "call")
    if short_call == None or long_call == None:
        return None
    entry_legs = [ctx.leg(short_call, "sell", 1), ctx.leg(long_call, "buy", 1)]
    credit = short_call.mid - long_call.mid
    if ctx.cmp(credit, 0.0) <= 0:
        return None
    return [entry_legs, ctx.snap_to_tick(credit), "credit"]
Long call debit spread (bullish), max loss is the debit paid:

def build_call_debit_spread(ctx):
    lower_s = ctx.find_strike_by_delta("call", 0.45)
    upper_s = ctx.find_strike_by_delta("call", 0.25)
    if lower_s == None or upper_s == None:
        return None
    lower_call = ctx.option(lower_s, "call")
    upper_call = ctx.option(upper_s, "call")
    if lower_call == None or upper_call == None:
        return None
    entry_legs = [ctx.leg(lower_call, "buy", 1), ctx.leg(upper_call, "sell", 1)]
    debit = lower_call.mid - upper_call.mid
    if ctx.cmp(debit, 0.0) <= 0:
        return None
    return [entry_legs, ctx.snap_to_tick(debit), "debit"]
Long butterfly (the body is the short strike; max profit sits there, max loss is the debit):

def build_call_butterfly(ctx):
    body_s = ctx.atm_strike()
    if body_s == None:
        return None
    lower_call = ctx.option(body_s - 25, "call")
    body_call = ctx.option(body_s, "call")
    upper_call = ctx.option(body_s + 25, "call")
    if lower_call == None or body_call == None or upper_call == None:
        return None
    entry_legs = [
        ctx.leg(lower_call, "buy", 1),
        ctx.leg(body_call, "sell", 2),
        ctx.leg(upper_call, "buy", 1),
    ]
    debit = lower_call.mid + upper_call.mid - (2.0 * body_call.mid)
    if ctx.cmp(debit, 0.0) <= 0:
        return None
    return [entry_legs, ctx.snap_to_tick(debit), "debit"]
Broken-wing butterfly — same shape, one wing widened and the whole thing moved OTM so it takes in a credit:

def build_broken_wing(ctx):
    body_s = ctx.find_strike_by_delta("call", 0.25)
    if body_s == None:
        return None
    lower_call = ctx.option(body_s - 25, "call")
    body_call = ctx.option(body_s, "call")
    upper_call = ctx.option(body_s + 100, "call")
    if lower_call == None or body_call == None or upper_call == None:
        return None
    entry_legs = [
        ctx.leg(lower_call, "buy", 1),
        ctx.leg(body_call, "sell", 2),
        ctx.leg(upper_call, "buy", 1),
    ]
    net = lower_call.mid + upper_call.mid - (2.0 * body_call.mid)
    return [entry_legs, ctx.snap_to_tick(net if net >= 0.0 else -net), "credit" if net >= 0.0 else "debit"]
5. Entry conditions
The window owns where an entry may execute. Your conditions own when inside it. Never pre-gate on the clock — the platform already does that.

Opening gap versus the previous session's close:

def on_tick(ctx):
    o = ctx.spx_open()
    pc = ctx.prev_spx_close()
    if o != None and pc != None and ctx.cmp(o - pc, 5.0) >= 0:      # gapped up 5+ points
        ctx.open_trade("gap_up_condor", build_condor)
    # ctx.cmp(pc - o, 5.0) >= 0 for a gap DOWN
Move from the open, and a VIX gate:

def on_tick(ctx):
    chg = ctx.spx_change_pct()
    v = ctx.vix()
    if chg == None or v == None:
        return                                              # no market data this tick
    if ctx.cmp(chg, -0.01) <= 0 and ctx.cmp(v, 20.0) >= 0:   # down 1%+ with VIX 20+
        ctx.open_trade("dip_put_spread", build_put_credit_spread)
Option-implied expected move gate — always guard None so a not-yet-computed move can't read as zero:

def on_tick(ctx):
    em = ctx.expected_move()
    if em == None:
        return
    if ctx.cmp(em, 30.0) >= 0:
        ctx.open_trade("wide_condor", build_condor)
A clock term inside the window, deciding when the condition is read (declare {"start": "09:31", "end": "11:01"} for this one):

def on_tick(ctx):
    if ctx.between("10:30", "10:31"):
        if ctx.cmp(ctx.spx_change_pct(), -0.005) <= 0:
            ctx.open_trade("late_dip", build_put_credit_spread)
Once the condition is true, the trade is committed — there is no undo for a signal that flickers.

6. Several trades
One trade is the default. A second one is for a genuinely different event: a re-entry after a stop, a second signal, a later hedge. Every trade needs its own builder — two trades sharing one builder are identical legs, i.e. one trade at double size.

Re-entry after the first trade stops:

def on_tick(ctx):
    ctx.open_trade("first", build_condor)
    for t in ctx.trades():
        if t.label == "first" and t.status == "stopped":
            ctx.open_trade("second", build_condor)          # idempotent: opens once, forever
Two structures at two different times — one window spans both:

PLATFORM_ENTRY_WINDOW = {"start": "09:31", "end": "14:01"}

def on_tick(ctx):
    if ctx.between("09:31", "09:32"):
        ctx.open_trade("morning_condor", build_condor)
    if ctx.between("14:00", "14:01"):
        ctx.open_trade("afternoon_call_spread", build_call_credit_spread)
Sizing: quantity is the third argument to ctx.leg — ctx.leg(short_call, "sell", 2). Fixed counts only; never size off account state.

7. Exits
One resting close per trade, maximum — normally the take-profit. Everything else is ctx.close_trade.

Profit target on a credit book, priced at the target and triggered on the same number:

PROFIT_AT = 0.50                                   # banks 50% of the credit

def on_session_start(ctx):
    ctx.state["closing"] = {}
    ctx.state["rearm"] = False

def _take_profit(ctx, t, price, effect):
    tp_legs = []
    for p in t.legs:
        act = "buy" if p.direction == "short" else "sell"      # these CLOSE, so they oppose the entry
        tp_legs.append(ctx.leg(p.instrument, act, p.quantity))
    o = ctx.take_profit_order(t, tp_legs, price, effect)
    if o == None:
        return
    ctx.state["closing"][t.label] = True
    ctx.log("exit", reason="profit_target", trade=t.label)

def on_tick(ctx):
    if ctx.state["rearm"]:
        ctx.state["rearm"] = False
        if len(ctx.open_orders()) == 0:
            ctx.state["closing"] = {}
    ctx.open_trade("condor", build_condor)
    for t in ctx.trades():
        if t.status != "open":
            continue
        if ctx.state["closing"].get(t.label):
            continue
        prem = t.entry_fill_price                     # per-share, same scale as ctx.net_mid
        if ctx.cmp(prem, 0.0) <= 0:
            continue
        c = ctx.net_mid(t.legs)                       # cost to close the credit book
        tick = 0.10 if prem >= 3.0 else 0.05
        tp = ctx.snap_to_tick((1.0 - PROFIT_AT) * prem)
        if tp > prem - tick:
            tp = ctx.snap_to_tick(prem - tick)        # never rest at breakeven
        if tp < 0.05:
            tp = 0.05
        if ctx.cmp(c, tp) <= 0:
            _take_profit(ctx, t, tp, "debit")
Debit book, same idea — the target steps up, the trigger flips sign, and the close collects a credit:

        c = ctx.net_mid(t.legs)
        value = -c                                    # a debit book's value is the negation
        tp = ctx.snap_to_tick((1.0 + PROFIT_AT) * prem)
        if tp < prem + tick:
            tp = ctx.snap_to_tick(prem + tick)
        if ctx.cmp(-c, tp) >= 0:
            _take_profit(ctx, t, tp, "credit")
Stop-loss, time exit, and a stop-loss condition that doubles the credit — all ctx.close_trade, all plural of "get me out of this one":

def on_tick(ctx):
    ctx.open_trade("condor", build_condor)
    for t in ctx.trades():
        if t.status != "open":
            continue
        prem = t.entry_fill_price
        if ctx.cmp(prem, 0.0) <= 0:
            continue
        c = ctx.net_mid(t.legs)

        if ctx.cmp(c, prem * 2.0) >= 0:               # cost doubled the credit
            ctx.log("exit", reason="stop_loss", trade=t.label)
            ctx.close_trade(t, "stop_loss")
            continue

        if ctx.minutes_to_close() <= 10:
            ctx.log("exit", reason="time_exit", trade=t.label)
            ctx.close_trade(t, "time_exit")
            continue
Whole-session close 10 minutes before the bell — use minutes-to-close, never a hard-coded afternoon clock time, so half-days work:

def on_tick(ctx):
    ctx.open_trade("condor", build_condor)
    if ctx.minutes_to_close() <= 10:
        ctx.log("exit", reason="time_exit")
        ctx.liquidate("time_exit")
        return                                        # nothing below this line may run
A resting stop order instead of a take-profit, when the user asks for one:

def on_tick(ctx):
    for t in ctx.trades():
        if t.status != "open" or ctx.state["closing"].get(t.label):
            continue
        stop_legs = []
        for p in t.legs:
            act = "buy" if p.direction == "short" else "sell"
            stop_legs.append(ctx.leg(p.instrument, act, p.quantity))
        o = ctx.stop_loss_order(t, stop_legs, ctx.snap_to_tick(t.entry_fill_price * 2.0), "debit")
        if o == None:
            continue
        ctx.state["closing"][t.label] = True
        ctx.log("exit", reason="stop_order", trade=t.label)
8. Entry-anchored triggers
Anchors come from the fill, never from a nominal target. on_order_filled is the terminal-outcome callback — it fires for fills and cancels and rejections, and can be delivered more than once, so guard on order.status == "filled" and keep it idempotent.

def on_session_start(ctx):
    ctx.state["entry_delta"] = None

def on_order_filled(ctx, order):
    if order.status != "filled":
        ctx.state["rearm"] = True           # routine re-price; re-check the book next tick
        return
    if ctx.state["entry_delta"] == None:
        for p in order.legs:
            if p.direction == "short" and p.instrument.option_type == "call":
                o = ctx.option(p.instrument.strike, "call")
                if o != None:
                    ctx.state["entry_delta"] = o.delta

def on_tick(ctx):
    ctx.open_trade("condor", build_condor)
    base = ctx.state["entry_delta"]
    for t in ctx.trades():
        if t.status != "open":
            continue
        if base == None:
            continue
        for p in t.legs:
            if p.direction != "short":
                continue
            o = ctx.option(p.instrument.strike, p.instrument.option_type)
            if o == None:
                continue
            d = o.delta
            if d < 0.0:
                d = -d
            b = base
            if b < 0.0:
                b = -b
            if ctx.cmp(d, 2.0 * b) >= 0:
                ctx.log("exit", reason="delta_stop", trade=t.label)
                ctx.close_trade(t, "delta_stop")
If a fill callback never arrived, rebuild the baseline from the trade's own cost basis rather than re-anchoring to the current market — p.avg_price per leg, signed by p.direction.

9. Reading the book
    for t in ctx.trades():
        ctx.log("status", trade=t.label, state=t.status, pl=t.unrealized_pl)
        for p in t.legs:
            # p.direction is "long" / "short"; p.quantity int; p.avg_price and p.price are per-share
            # p.instrument carries identity only: strike, option_type, expiry_date — no greeks
            ctx.log("leg", trade=t.label, strike=p.instrument.strike, kind=p.instrument.option_type)
Units: every option price is per-share; multiply by 100 for one contract's dollars. p.unrealized_pl, t.unrealized_pl, t.realized_pl, t.mark are already dollars — never multiply those. ctx.net_mid(t.legs) is the per-share cost to close one unit of the structure at any contract count, so it compares directly against t.entry_fill_price. Always pass one trade's legs; mixing two trades nets them against each other.

10. Guarding the handles
    for t in ctx.trades():
        if t.status != "open":
            continue                                  # working / closing / closed / stopped / not_filled
        if ctx.state["closing"].get(t.label):
            continue                                  # a resting close is already working for it
Terminal statuses are only closed, stopped, not_filled. A resting take-profit does not change a trade's status. Never open on_tick with an early return on ctx.open_orders() — a resting take-profit and another trade's entry both show up there, and that gate would hide your own trades from your own stop for the rest of the day.

11. What doesn't exist
No ctx.enter, no ctx.positions(), no market/stop/stop-limit order functions, no ctx.halt, no account or buying-power reads, no ctx.replace, no pre-window or post-window clock gates, no entry retry or chase loops, no naked shorts of any kind, no greeks other than live delta, no imports. Entries are the platform's order once you call ctx.open_trade; closes are the platform's work once you call ctx.close_trade or ctx.liquidate.

Tell me the trade you want built — for example a 16-delta iron condor with a 50% profit target, or a 20-delta put credit spread held to settlement — and I'll write the strategy itself.

how do i actively monitor a position for a stop (like arm a trialing profit at 50% and close if it drops 40% from it's highest  profit %) and what other sources do i hjave for data, with examples? EM VIX, volume, volatility, moving average, rsi, vwap, orderbook?  i need comprehensive list with examples

Thought for 1m 41s
Two parts: the monitoring mechanics first, then the complete inventory of data you can and cannot read.

Part A — Active monitoring and a trailing profit lock
Monitoring is not a resting order problem here. on_tick fires every second and ctx.net_mid(t.legs) gives you the live cost to close, so you monitor by comparing numbers each tick and hand the trade to the platform with ctx.close_trade when a condition trips. A trailing stop is a moving threshold, so it can never be a resting order — a resting order would be abandoned at a stale price. A stop condition is a get-me-out, and get-me-outs are always ctx.close_trade.

Three rules make it work:

The peak lives in ctx.state, keyed by trade label, and only ever rises. It is your latch, not an order attribute.
Seed every state key you read in on_session_start. Reading an unseeded key raises and kills the tick.
The peak is a sampled high. You see the cost to close once per tick, so "highest profit" is the highest you observed, not a continuous maximum.
Credit book (short structure), armed at 50% profit, closed after giving back 40% of peak profit, with a hard stop that always outranks the trail:

PLATFORM_ENTRY_WINDOW = {"start": "09:31", "end": "09:32"}

ARM_AT    = 0.50     # arm the trail once 50% of the credit has been banked
GIVE_BACK = 0.40     # close after surrendering 40% of the peak profit
HARD_STOP = 2.00     # close when the cost to close reaches 2x the credit

def on_session_start(ctx):
    ctx.state["peak"] = {}          # label -> highest profit fraction seen
    ctx.state["armed"] = {}         # label -> the arm event has been logged
    ctx.state["closing"] = {}       # label -> a close has been handed over
    ctx.state["rearm"] = False

def on_tick(ctx):
    if ctx.state["rearm"]:
        ctx.state["rearm"] = False
        if len(ctx.open_orders()) == 0:
            ctx.state["closing"] = {}

    ctx.open_trade("condor", build_condor)      # label is the latch

    for t in ctx.trades():
        if t.status != "open":
            continue
        if ctx.state["closing"].get(t.label):
            continue

        prem = t.entry_fill_price               # per-share credit, same scale as net_mid
        if ctx.cmp(prem, 0.0) <= 0:
            continue

        c = ctx.net_mid(t.legs)                 # cost to close, per share, falls as the trade wins
        frac = (prem - c) / prem                # profit as a fraction of the credit

        peak = ctx.state["peak"].get(t.label)
        if peak == None:
            peak = frac
        if ctx.cmp(frac, peak) > 0:
            peak = frac
        ctx.state["peak"][t.label] = peak

        if ctx.cmp(c, prem * HARD_STOP) >= 0:
            ctx.state["closing"][t.label] = True
            ctx.log("exit", reason="hard_stop", trade=t.label)
            ctx.close_trade(t, "hard_stop")
            continue

        if ctx.cmp(peak, ARM_AT) < 0:
            continue                            # trail not armed yet

        if ctx.state["armed"].get(t.label) == None:
            ctx.state["armed"][t.label] = True
            ctx.log("trail_armed", trade=t.label, peak=peak)

        if ctx.cmp(frac, peak * (1.0 - GIVE_BACK)) <= 0:
            ctx.state["closing"][t.label] = True
            ctx.log("exit", reason="trail_give_back", trade=t.label, peak=peak)
            ctx.close_trade(t, "trail_give_back")
            continue
Debit book (long structure) — same shape, two sign flips: value is the negation of net_mid, and the hard stop is measured on that value.

        value = -ctx.net_mid(t.legs)            # current value of the long structure, per share
        frac = (value - prem) / prem            # profit as a fraction of the debit paid
        # ... same peak latch on frac ...
        if ctx.cmp(value, prem * 0.50) <= 0:    # lost half the debit
            ctx.state["closing"][t.label] = True
            ctx.log("exit", reason="hard_stop", trade=t.label)
            ctx.close_trade(t, "hard_stop")
            continue
Variants you may want:

Give-back measured in dollars instead of percent of credit — latch t.unrealized_pl (already dollars, never multiply), keep the running peak, close when it falls to peak_pl * (1.0 - GIVE_BACK).
A floor so a tiny peak cannot arm the trail — require both peak >= ARM_AT and peak * (1.0 - GIVE_BACK) >= 0.10, so a trade that peaked at 12% does not get trailed out on noise.
Cap the give-back in credit terms — if ctx.cmp(c, prem * 0.20) >= 0 once armed, i.e. never surrender more than 80% of the credit from the peak.
Whole-session trail — identical logic, but the close is ctx.liquidate("trail_exit").
Pitfalls specific to this pattern:

No resting take-profit on the same trade. One resting close per trade maximum, and a take-profit at 50% would fire exactly when you want to keep running. Here every exit is conditional, so all exits are ctx.close_trade.
Never track the peak inside a builder. Builders are pure construction from the current market and cannot read or write ctx.state; a state-dependent entry condition belongs in on_tick.
Never reset the peak on a pullback. Only overwrite it upward, or the trail walks backwards.
Log the arm event once, not per tick. The armed latch exists for exactly that.
A close coming back unfilled is routine. Never latch a peak or a status off a placement; the rearm flag clears the working flags on the next tick once nothing is working.
Part B — Every data source available, and what does not exist
1. Underlying price
ctx.spx()                # current SPX, None if no data this tick
ctx.spx_change_pct()     # decimal vs today's open: -0.0125 = down 1.25%
ctx.spx_open()           # today's open price
ctx.prev_spx_close()     # previous recorded session's close
Opening gap, the only true gap read available:

    o = ctx.spx_open()
    pc = ctx.prev_spx_close()
    if o != None and pc != None and ctx.cmp(pc - o, 5.0) >= 0:
        ctx.open_trade("gap_down", build_call_credit_spread)      # gapped down 5+ points
Position within today's expected move — a clean way to say "the market has spent its move":

    em = ctx.expected_move()
    o = ctx.spx_open()
    px = ctx.spx()
    if em == None or o == None or px == None:
        return
    travelled = (px - o) / em            # 0.0 = at the open, 1.0 = a full expected move, -1.0 = down a full one
    if ctx.cmp(travelled, 0.75) >= 0:
        ctx.open_trade("fade_call_spread", build_call_credit_spread)
2. Volatility
ctx.vix()                # current VIX, None in roughly the first 30 s of the session
ctx.vix_open()           # today's VIX open
ctx.prev_vix_close()     # previous session's VIX close
ctx.expected_move()      # option-implied daily move in points, straddle-derived; None early
Derived reads: implied move as a percentage of spot, VIX change on the day, VIX versus its own open, and a term-free "is today priced for movement" filter.

    v = ctx.vix()
    vo = ctx.vix_open()
    em = ctx.expected_move()
    o = ctx.spx_open()
    if v == None or vo == None or em == None or o == None:
        return
    if ctx.cmp(v - vo, 2.0) >= 0 and ctx.cmp(em / o, 0.008) >= 0:   # VIX up 2 and an 0.8% implied move
        ctx.open_trade("wide_condor", build_condor)
3. The option chain
ctx.option_chain()                      # sorted list of strikes, or None when the tick has no chain
ctx.option(strike, "put")               # bid, ask, mid, delta for that strike
ctx.find_strike_by_delta("put", 0.20)   # absolute delta, calls and puts alike
ctx.find_strike_by_offset("call", 50)   # points OTM from spot; negative = ITM
ctx.atm_strike()                        # nearest listed strike to spot
Derived chain reads — these are the closest thing to liquidity and skew data the platform exposes:

    k = ctx.atm_strike()
    if k == None:
        return
    call = ctx.option(k, "call")
    put = ctx.option(k, "put")
    if call == None or put == None:
        return
    straddle = call.mid + put.mid                       # ≈ the option-implied move, in points
    spread = (call.ask - call.bid) + (put.ask - put.bid)   # liquidity read: wide = poor conditions
    if ctx.cmp(spread, 1.00) <= 0:
        ctx.open_trade("condor", build_condor)
    kp = ctx.find_strike_by_delta("put", 0.25)
    kc = ctx.find_strike_by_delta("call", 0.25)
    if kp == None or kc == None:
        return
    p25 = ctx.option(kp, "put")
    c25 = ctx.option(kc, "call")
    if p25 == None or c25 == None:
        return
    if ctx.cmp(c25.mid, 0.0) <= 0:
        return
    ratio = p25.mid / c25.mid          # > 1 means puts are bid relative to calls
Delta is also your only live greek: read it per held leg with ctx.option(p.instrument.strike, p.instrument.option_type).delta. The instrument handle itself carries identity only — strike, type, expiry — no greeks, no prices.

4. Your own book — the richest real-time source
ctx.trades()                 # every trade this session; t.status, t.entry_fill_price, t.legs
t.unrealized_pl               # dollars, already net of nothing but the mark
t.realized_pl                 # dollars
ctx.net_mid(t.legs)           # per-share cost to close one unit of that trade
p.direction, p.quantity       # "long"/"short", int
p.avg_price, p.price          # per-share entry and current mid
p.unrealized_pl               # dollars
ctx.open_orders()             # what is actually working right now
This is what makes delta-based and premium-based management possible without any historical data: you compare the live mark of your own legs to the mark you entered at.

5. Clock
ctx.now()                     # Time: .hour .minute .second .weekday()
ctx.session_open()            # 09:30 regular days, same on half-days
ctx.session_close()           # 16:00, or 13:00 on half-days
ctx.minutes_to_close()
ctx.at("10:30")               # true every tick in that minute
ctx.between("09:35", "10:00") # half-open: 09:35:00 up to but not including 10:00:00
6. Series you build yourself from sampled state
The platform exposes no historical bars, so any "average" or "range" is something you accumulate inside ctx.state. A session high/low and where price sits inside it is the most robust of these:

def on_session_start(ctx):
    ctx.state["hi"] = None
    ctx.state["lo"] = None
    ctx.state["n"] = 0
    ctx.state["sum"] = 0.0

def _sample(ctx):
    px = ctx.spx()
    if px == None:
        return
    hi = ctx.state["hi"]
    lo = ctx.state["lo"]
    if hi == None or ctx.cmp(px, hi) > 0:
        ctx.state["hi"] = px
    if lo == None or ctx.cmp(px, lo) < 0:
        ctx.state["lo"] = px
    ctx.state["n"] = ctx.state["n"] + 1
    ctx.state["sum"] = ctx.state["sum"] + px

def _range_position(ctx):                 # 0.0 at the session low, 1.0 at the session high
    hi = ctx.state["hi"]
    lo = ctx.state["lo"]
    px = ctx.spx()
    if hi == None or lo == None or px == None:
        return None
    if ctx.cmp(hi - lo, 0.0) == 0:
        return 0.5
    return (px - lo) / (hi - lo)

def _running_mean(ctx):                   # drift read, not a bar-based average
    if ctx.state["n"] == 0:
        return None
    return ctx.state["sum"] / ctx.state["n"]
Caveat worth knowing: the divisor is a tick count, and ticks per minute vary, so a sampled mean is a slow drift measure — not a substitute for a defined moving average. Session high/low/range-position is the sturdier momentum read because it does not care how many samples landed.

7. What does not exist, and the closest substitute
Not available in any form — no data source, no import, no workaround:

Volume of any kind, index or option, cumulative or per-tick.
Bid/ask size and order book depth. The chain exposes price and delta only; there are no quotes to stack, so no book, no imbalance, no tape.
VWAP. Requires volume. Cannot be built.
RSI, stochastic, MACD, ATR, Bollinger, any indicator needing a lookback series. The closest is session range position above, or a running mean of sampled prices.
Moving averages over real bars. Only the sampled mean above.
Per-option implied volatility. Volatility enters only through VIX and the option-implied expected move.
Gamma, theta, vega, rho, open interest, prior-day intraday ranges, put/call volume ratio.
News, earnings, economic calendars, any fundamental.
Account equity, cash, buying power. Sizing is fixed contract counts by design.
So: an RSI or VWAP or volume-profile strategy cannot be built faithfully here, and if you ask for one I will build the nearest thing the platform can honestly express and tell you exactly what was substituted. VIX plus the expected move covers volatility, delta covers moneyness and directional risk, ATM spread width covers liquidity, and the chain's 25-delta put/call blend covers skew.

For surfacing any of this to your feed without spamming the log, ctx.signal("trail_armed", peak=peak) publishes a structured event; ctx.log stays for material events only — entries, exits, the arm moment.

Tell me which structure you want the trailing exit attached to and I'll write the whole strategy around it.

